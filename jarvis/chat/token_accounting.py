"""Canonical token normalization and measurement-integrity accounting.

Defines one authoritative token schema used across turn recording
(``jarvis.chat.usage``), pricing (``jarvis.chat.pricing``), and historical
analytics (``jarvis.chat.usage_dashboard``):

Canonical Token Definitions
===========================
1. ``uncached_input_tokens``:
   Prompt tokens billed at the standard input rate (excluding cache reads and
   cache creation writes). In gateway ``sessions.list`` rows, ``inputTokens``
   is already uncached input.
2. ``cached_input_tokens`` (``cache_read_tokens``):
   Input tokens served from a prompt cache hit (Anthropic ``cache_read_input_tokens``,
   OpenAI ``cached_tokens``, Gemini ``cachedContentTokenCount``, DeepSeek
   ``prompt_cache_hit_tokens``, gateway ``cacheRead``). Stored as ``None`` when
   cache reporting is unavailable, never coerced to ``0``.
3. ``cache_write_tokens``:
   Tokens written to a prompt cache (Anthropic ``cache_creation_input_tokens``,
   gateway ``cacheWrite``). ``None`` when cache reporting is unavailable.
4. ``output_tokens``:
   Generated completion tokens (including reasoning/thinking tokens when the
   provider embeds reasoning inside completion tokens, as Anthropic, OpenAI,
   DeepSeek, and OpenRouter do).
5. ``reasoning_tokens``:
   Numerical reasoning/thinking token count when authoritatively reported
   (``reasoningTokens``, ``completion_tokens_details.reasoning_tokens``,
   ``output_tokens_details.reasoning_tokens``, ``thoughtsTokenCount``). ``None``
   when unavailable; never estimated from reply text.
6. ``displayed_tokens`` (primary ``Tokens`` metric):
   ``uncached_input_tokens + cache_write_tokens + output_tokens``
   (plus ``reasoning_tokens`` only when ``reasoning_included_in_output`` is
   explicitly ``False``). Matches ``Input + Output`` in the dashboard UI.
7. ``total_processed_tokens`` (``processedTokens``):
   ``displayed_tokens + cached_input_tokens`` — total tokens processed by the
   model including reused cached input.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


def valid_token_count(value) -> int | None:
	"""Parse a non-negative integer token count; reject booleans, NaN/Inf, floats, and negatives."""
	if value is None or isinstance(value, bool):
		return None
	if isinstance(value, float):
		if not math.isfinite(value) or not value.is_integer():
			return None
		iv = int(value)
		return iv if iv >= 0 else None
	if isinstance(value, int):
		return value if value >= 0 else None
	if isinstance(value, str):
		text = value.strip()
		if not text:
			return None
		try:
			iv = int(text)
		except ValueError:
			return None
		return iv if iv >= 0 else None
	return None


def valid_cost_usd(value) -> Decimal | None:
	"""Parse a finite non-negative USD cost as ``Decimal``."""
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


@dataclass(frozen=True)
class NormalizedUsage:
	input_tokens: int | None
	uncached_input_tokens: int | None
	cached_input_tokens: int | None
	cache_read_tokens: int | None
	cache_write_tokens: int | None
	output_tokens: int | None
	reasoning_tokens: int | None
	reasoning_included_in_output: bool | None
	total_processed_tokens: int | None
	displayed_tokens: int | None
	estimated_output_tokens: bool
	cache_reported: bool
	reasoning_reported: bool
	missing_usage: bool
	inconsistent: bool
	source: str
	measurement_status: str
	provider_cost_usd: Decimal | None = None
	provider_cost_reported: bool = False
	service_tier: str = ""
	cache_ttl: str = ""
	included_reasoning_tokens: int | None = None
	additional_reasoning_tokens: int | None = None
	input_reported: bool = False
	output_reported: bool = False
	input_authoritative: bool = False
	output_authoritative: bool = False
	measurement_source: str = ""


def _extract_reasoning_details(
	usage_obj: dict | None,
) -> tuple[int | None, bool | None, int | None, int | None, bool]:
	"""Extract reasoning tokens, inclusion semantics, and optional split counters.

	Returns ``(total_reasoning, included_in_output, included_reasoning, additional_reasoning, invalid)``.
	``included_in_output`` is ``True`` (all included), ``False`` (all separate), or ``None`` (mixed/unknown).
	"""
	if not isinstance(usage_obj, dict):
		return None, None, None, None, False

	has_inc_key = "includedReasoningTokens" in usage_obj or "included_reasoning_tokens" in usage_obj
	has_add_key = "additionalReasoningTokens" in usage_obj or "additional_reasoning_tokens" in usage_obj
	raw_inc = (
		usage_obj.get("includedReasoningTokens")
		if "includedReasoningTokens" in usage_obj
		else usage_obj.get("included_reasoning_tokens")
	)
	raw_add = (
		usage_obj.get("additionalReasoningTokens")
		if "additionalReasoningTokens" in usage_obj
		else usage_obj.get("additional_reasoning_tokens")
	)
	parsed_inc = valid_token_count(raw_inc)
	parsed_add = valid_token_count(raw_add)
	invalid_split = (has_inc_key and raw_inc is not None and parsed_inc is None) or (
		has_add_key and raw_add is not None and parsed_add is None
	)

	raw_total = None
	has_total_key = False
	for key in ("reasoningTokens", "reasoning_tokens", "thinkingTokens", "thinking_tokens"):
		if key in usage_obj:
			has_total_key = True
			raw_total = usage_obj.get(key)
			break
	parsed_total = valid_token_count(raw_total)
	invalid_total = has_total_key and raw_total is not None and parsed_total is None

	if invalid_split or invalid_total:
		return None, None, None, None, True

	if has_inc_key or has_add_key:
		inc_val = parsed_inc or 0
		add_val = parsed_add or 0
		tot_val = parsed_total if parsed_total is not None else (inc_val + add_val)
		if parsed_total is not None and (inc_val + add_val) != parsed_total:
			return tot_val, None, inc_val, add_val, True
		if inc_val > 0 and add_val > 0:
			inc_flag: bool | None = None
		elif add_val > 0:
			inc_flag = False
		elif inc_val > 0:
			inc_flag = True
		else:
			raw_flag = usage_obj.get("reasoningIncludedInOutput")
			inc_flag = raw_flag if (isinstance(raw_flag, bool) or raw_flag is None) else True
		return tot_val, inc_flag, inc_val, add_val, False

	if has_total_key and parsed_total is not None:
		if "reasoningIncludedInOutput" in usage_obj:
			raw_flag = usage_obj.get("reasoningIncludedInOutput")
			if raw_flag is None:
				return parsed_total, None, None, None, False
			if isinstance(raw_flag, bool):
				return (
					parsed_total,
					raw_flag,
					parsed_total if raw_flag else 0,
					0 if raw_flag else parsed_total,
					False,
				)
		return parsed_total, True, parsed_total, 0, False

	# Direct numeric `reasoning` field (some normalized payloads); ignore dicts/bools.
	if "reasoning" in usage_obj and not isinstance(usage_obj.get("reasoning"), dict):
		raw_r = usage_obj.get("reasoning")
		cnt = valid_token_count(raw_r)
		if cnt is not None:
			return cnt, True, cnt, 0, False
		if raw_r is not None:
			return None, None, None, None, True

	for details_key in (
		"completion_tokens_details",
		"output_tokens_details",
		"completionTokensDetails",
		"outputTokensDetails",
	):
		details = usage_obj.get(details_key)
		if isinstance(details, dict):
			has_dt_key = "reasoning_tokens" in details or "reasoningTokens" in details
			raw_dt = (
				details.get("reasoning_tokens")
				if "reasoning_tokens" in details
				else details.get("reasoningTokens")
			)
			cnt = valid_token_count(raw_dt)
			if cnt is not None:
				return cnt, True, cnt, 0, False
			if has_dt_key and raw_dt is not None:
				return None, None, None, None, True

	# Gemini usageMetadata.thoughtsTokenCount (separately reported alongside candidatesTokenCount)
	for key in ("thoughtsTokenCount", "thoughts_token_count"):
		if key in usage_obj:
			raw_t = usage_obj.get(key)
			cnt = valid_token_count(raw_t)
			if cnt is not None:
				# When raw Gemini `candidatesTokenCount` is present without gateway normalization,
				# thoughtsTokenCount is excluded from candidatesTokenCount.
				has_raw_gemini = "candidatesTokenCount" in usage_obj or "candidates_token_count" in usage_obj
				inc = not has_raw_gemini
				return cnt, inc, (cnt if inc else 0), (0 if inc else cnt), False
			if raw_t is not None:
				return None, None, None, None, True

	return None, None, None, None, False


def extract_reasoning_tokens(usage_obj: dict | None) -> tuple[int | None, bool | None]:
	"""Extract authoritative numerical reasoning tokens and inclusion semantics from a
	gateway or provider usage dict.

	Returns ``(reasoning_tokens, included_in_output)`` where ``included_in_output`` is
	``None`` when unknown/mixed, ``True`` when embedded in output, and ``False`` when separate.
	Never reads or exposes private reasoning text.
	"""
	total, inc, _inc_tok, _add_tok, invalid = _extract_reasoning_details(usage_obj)
	if invalid:
		return None, None
	return total, inc


_USD_COST_TRUSTED_PROVIDERS: frozenset[str] = frozenset({"openrouter"})


def extract_provider_cost(usage_obj: dict | None, *, provider: str = "") -> tuple[Decimal | None, str]:
	"""Extract provider-reported monetary cost and verify USD currency provenance.

	``cost`` is ``{"total", "currency"}``, or a plain number from OpenRouter (its credits are
	USD). Never treats an unverified cost with unknown/foreign currency as USD.
	"""
	if not isinstance(usage_obj, dict):
		return None, ""
	prov = (provider or usage_obj.get("provider") or "").strip().lower()
	explicit_cur = (
		str(
			usage_obj.get("costCurrency") or usage_obj.get("cost_currency") or usage_obj.get("currency") or ""
		)
		.strip()
		.upper()
	)
	cost = usage_obj.get("cost")
	if isinstance(cost, dict):
		cur = str(cost.get("currency") or explicit_cur or "").strip().upper()
		if cur and cur != "USD":
			return None, cur
		if cur == "USD" or prov in _USD_COST_TRUSTED_PROVIDERS or cost.get("isUsd") is True:
			d = valid_cost_usd(cost.get("total"))
			if d is not None:
				return d, "USD"
	elif prov in _USD_COST_TRUSTED_PROVIDERS and explicit_cur in ("", "USD"):
		d = valid_cost_usd(cost)
		if d is not None:
			return d, "USD"
	for key in ("costUsd", "cost_usd", "totalCostUsd"):
		if key in usage_obj:
			if explicit_cur and explicit_cur != "USD":
				return None, explicit_cur
			d = valid_cost_usd(usage_obj.get(key))
			if d is not None:
				return d, "USD"
	return None, explicit_cur


def extract_provider_cost_usd(usage_obj: dict | None, *, provider: str = "") -> Decimal | None:
	"""Extract authoritative provider-reported USD cost when USD currency is verified."""
	amount, currency = extract_provider_cost(usage_obj, provider=provider)
	return amount if currency == "USD" else None


def _is_raw_cached_included(payload: dict, provider: str, explicit: bool | None) -> bool:
	if explicit is not None:
		return explicit
	if isinstance(payload.get("cacheReadIncludedInInput"), bool):
		return payload["cacheReadIncludedInInput"]
	# Gateway rows (`inputTokens` / `cacheRead` / `cacheWrite`) already separate uncached input.
	if "inputTokens" in payload or "cacheRead" in payload or "cacheWrite" in payload:
		return False
	# Anthropic `input_tokens` excludes cache_read_input_tokens and cache_creation_input_tokens.
	if "cache_read_input_tokens" in payload or "cache_creation_input_tokens" in payload:
		return False
	# DeepSeek `prompt_cache_hit_tokens` + `prompt_cache_miss_tokens`: if `prompt_tokens` is used
	# alongside `prompt_cache_hit_tokens`, `prompt_tokens` includes hits; `prompt_cache_miss_tokens` is uncached.
	if "prompt_cache_miss_tokens" in payload:
		return False
	# OpenAI `prompt_tokens` + `prompt_tokens_details.cached_tokens` or Gemini `promptTokenCount` + `cachedContentTokenCount`:
	# cached tokens are included inside the reported input total.
	if (
		isinstance(payload.get("prompt_tokens_details"), dict)
		and "cached_tokens" in payload["prompt_tokens_details"]
	) or (
		isinstance(payload.get("input_tokens_details"), dict)
		and "cached_tokens" in payload["input_tokens_details"]
	):
		return True
	if "cachedContentTokenCount" in payload or "prompt_cache_hit_tokens" in payload:
		return True
	return False


def normalize_usage_payload(
	payload: dict | None,
	*,
	provider: str | None = None,
	cached_included_in_input: bool | None = None,
	reasoning_included_in_output: bool | None = None,
	estimated_input: bool = False,
	estimated_output: bool = False,
	partial_streaming: bool = False,
	authoritative: bool | None = None,
	source: str = "gateway",
	measurement_source: str | None = None,
) -> NormalizedUsage:
	"""Normalize a gateway session/transcript usage row or raw provider usage payload
	without double-counting cached input, cache writes, or reasoning tokens.

	Missing input/output fields remain ``None`` and ``*_reported`` stays ``False``
	so downstream reconciliation can never mistake an omitted field for a measured zero.
	"""
	m_source = (measurement_source or source or "").strip()
	if not isinstance(payload, dict):
		return NormalizedUsage(
			input_tokens=None,
			uncached_input_tokens=None,
			cached_input_tokens=None,
			cache_read_tokens=None,
			cache_write_tokens=None,
			output_tokens=None,
			reasoning_tokens=None,
			reasoning_included_in_output=True,
			total_processed_tokens=None,
			displayed_tokens=None,
			estimated_output_tokens=False,
			cache_reported=False,
			reasoning_reported=False,
			missing_usage=True,
			inconsistent=False,
			source=source,
			measurement_status="missing",
			measurement_source=m_source,
		)

	prov = (provider or "").strip().lower()
	raw_in_val = None
	for key in (
		"inputTokens",
		"prompt_cache_miss_tokens",
		"input_tokens",
		"prompt_tokens",
		"promptTokenCount",
		"input",
	):
		if key in payload:
			raw_in_val = payload.get(key)
			break

	raw_out_val = None
	for key in (
		"outputTokens",
		"output_tokens",
		"completion_tokens",
		"candidatesTokenCount",
		"output",
	):
		if key in payload:
			raw_out_val = payload.get(key)
			break

	parsed_in = valid_token_count(raw_in_val)
	parsed_out = valid_token_count(raw_out_val)
	input_reported = parsed_in is not None
	output_reported = parsed_out is not None

	# Detect explicitly provided invalid/negative values (distinguish from absent).
	has_invalid_in = raw_in_val is not None and parsed_in is None
	has_invalid_out = raw_out_val is not None and parsed_out is None

	# Extract cache read & write
	cache_read_raw = None
	for key in (
		"cacheRead",
		"cache_read",
		"cache_read_input_tokens",
		"cachedContentTokenCount",
		"prompt_cache_hit_tokens",
	):
		if key in payload:
			cache_read_raw = payload.get(key)
			break
	if cache_read_raw is None:
		for details_key in ("prompt_tokens_details", "input_tokens_details"):
			details = payload.get(details_key)
			if isinstance(details, dict) and "cached_tokens" in details:
				cache_read_raw = details.get("cached_tokens")
				break

	cache_write_raw = None
	for key in ("cacheWrite", "cache_write", "cache_creation_input_tokens"):
		if key in payload:
			cache_write_raw = payload.get(key)
			break

	cache_read = valid_token_count(cache_read_raw)
	cache_write = valid_token_count(cache_write_raw)
	has_invalid_cache = (cache_read_raw is not None and cache_read is None) or (
		cache_write_raw is not None and cache_write is None
	)
	cache_reported = cache_read is not None or cache_write is not None

	# Extract reasoning (including split included vs additional when present)
	r_tokens, r_inc_detected, r_inc_tok, r_add_tok, has_invalid_reasoning = _extract_reasoning_details(
		payload
	)
	if reasoning_included_in_output is not None and r_inc_tok is None and r_add_tok is None:
		r_inc: bool | None = reasoning_included_in_output
		if r_tokens is not None:
			r_inc_tok = r_tokens if r_inc else 0
			r_add_tok = 0 if r_inc else r_tokens
	elif r_inc_detected is not None or (r_inc_tok is not None or r_add_tok is not None):
		r_inc = r_inc_detected
	else:
		r_inc = True
	reasoning_reported = r_tokens is not None

	provider_cost = extract_provider_cost_usd(payload, provider=prov)
	service_tier = str(payload.get("serviceTier") or payload.get("service_tier") or "").strip()[:32]
	cache_ttl = str(payload.get("cacheTtl") or payload.get("cache_ttl") or "").strip()[:16]

	if has_invalid_in or has_invalid_out or (not input_reported and not output_reported):
		is_invalid = bool(has_invalid_in or has_invalid_out or has_invalid_reasoning or has_invalid_cache)
		return NormalizedUsage(
			input_tokens=None,
			uncached_input_tokens=None,
			cached_input_tokens=cache_read,
			cache_read_tokens=cache_read,
			cache_write_tokens=cache_write,
			output_tokens=None,
			reasoning_tokens=r_tokens,
			reasoning_included_in_output=r_inc,
			total_processed_tokens=None,
			displayed_tokens=None,
			estimated_output_tokens=bool(estimated_output),
			cache_reported=cache_reported,
			reasoning_reported=reasoning_reported,
			missing_usage=True,
			inconsistent=is_invalid,
			source=source,
			measurement_status="invalid" if is_invalid else "missing",
			provider_cost_usd=provider_cost,
			provider_cost_reported=provider_cost is not None,
			service_tier=service_tier,
			cache_ttl=cache_ttl,
			included_reasoning_tokens=r_inc_tok,
			additional_reasoning_tokens=r_add_tok,
			input_reported=False,
			output_reported=False,
			input_authoritative=False,
			output_authoritative=False,
			measurement_source=m_source,
		)

	cr_val = cache_read or 0
	cw_val = cache_write or 0

	inconsistent = bool(has_invalid_reasoning or has_invalid_cache)
	if input_reported:
		in_val = int(parsed_in)
		included = _is_raw_cached_included(payload, prov, cached_included_in_input)
		if included:
			# Do not silently clamp inconsistent relationship (`cached > total_input`).
			if cr_val > in_val:
				inconsistent = True
				uncached_in: int | None = in_val
				total_in: int | None = in_val + cw_val
			else:
				uncached_in = in_val - cr_val
				total_in = in_val + cw_val
		else:
			uncached_in = in_val
			total_in = uncached_in + cr_val + cw_val
	else:
		uncached_in = None
		total_in = None

	# Keep `output_tokens` strictly equal to completion output (or None when omitted) so
	# missing output never looks like measured 0 and separate reasoning is never double-counted.
	out_total: int | None = int(parsed_out) if output_reported else None

	if reasoning_reported:
		if r_add_tok is not None:
			extra_reasoning = int(r_add_tok)
		elif r_inc is False:
			extra_reasoning = int(r_tokens or 0)
		else:
			extra_reasoning = 0
		if r_inc_tok is not None and out_total is not None and r_inc_tok > out_total:
			inconsistent = True
		elif r_inc is True and out_total is not None and (r_tokens or 0) > out_total:
			inconsistent = True
	else:
		extra_reasoning = 0

	if uncached_in is not None and out_total is not None:
		displayed: int | None = uncached_in + cw_val + out_total + extra_reasoning
		processed: int | None = displayed + cr_val
	else:
		displayed = None
		processed = None

	usage_src_raw = str(payload.get("usageSource") or payload.get("usage_source") or "").strip().lower()
	payload_partial = bool(
		partial_streaming
		or payload.get("partial")
		or payload.get("isPartial")
		or payload.get("usagePartial")
		or usage_src_raw in ("stream", "streaming", "partial", "snapshot", "estimate")
	)
	explicit_auth = (
		payload.get("usageAuthoritative")
		if isinstance(payload.get("usageAuthoritative"), bool)
		else authoritative
	)
	input_auth = bool(
		input_reported
		and not inconsistent
		and not estimated_input
		and not payload_partial
		and (explicit_auth is not False)
	)
	output_auth = bool(
		output_reported
		and not inconsistent
		and not estimated_output
		and not payload_partial
		and (explicit_auth is not False)
	)

	partial = (not input_reported) or (not output_reported) or payload_partial
	if inconsistent:
		status = "inconsistent"
	elif estimated_output:
		status = "estimated_output"
	elif estimated_input:
		status = "estimated"
	elif partial:
		status = "partial"
	elif displayed == 0 and cr_val == 0 and cw_val == 0:
		status = "valid_zero"
	elif displayed == 0 and (cr_val > 0 or cw_val > 0):
		status = "cache_only"
	else:
		status = "complete"

	return NormalizedUsage(
		input_tokens=total_in,
		uncached_input_tokens=uncached_in,
		cached_input_tokens=cache_read if cache_reported else None,
		cache_read_tokens=cache_read if cache_reported else None,
		cache_write_tokens=cache_write if cache_reported else None,
		output_tokens=out_total,
		reasoning_tokens=r_tokens if reasoning_reported else None,
		reasoning_included_in_output=r_inc,
		total_processed_tokens=processed,
		displayed_tokens=displayed,
		estimated_output_tokens=bool(estimated_output),
		cache_reported=cache_reported,
		reasoning_reported=reasoning_reported,
		missing_usage=False,
		inconsistent=inconsistent,
		source=source,
		measurement_status=status,
		provider_cost_usd=provider_cost,
		provider_cost_reported=provider_cost is not None,
		service_tier=service_tier,
		cache_ttl=cache_ttl,
		included_reasoning_tokens=r_inc_tok if reasoning_reported else None,
		additional_reasoning_tokens=r_add_tok if reasoning_reported else None,
		input_reported=input_reported,
		output_reported=output_reported,
		input_authoritative=input_auth,
		output_authoritative=output_auth,
		measurement_source=m_source,
	)
