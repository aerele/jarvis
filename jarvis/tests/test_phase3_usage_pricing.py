"""Phase 3 deterministic regression and multi-provider reconciliation tests.

Covers:
1. Provider-aware pricing (collision avoidance, catalog iteration independence,
   prefixes/aliases/versions/boundary safety, OpenRouter vs direct pricing,
   custom/free/local/unknown models, historical price snapshots, catalog outages).
2. Canonical token, cache, and reasoning accounting (input containing vs excluding
   cache reads, cache creation, zero/missing/cache-only, reasoning included vs
   separate, negative/boolean/NaN validation, no double counting).
3. Exact Decimal cost engine (fractional/tiny/large totals, precision across
   10,000 small requests, partial component pricing, per-request long-context
   thresholds before aggregation, distinct currency isolation, provider cost).
4. Idempotency, recovery, fallback, and reconciliation (estimated output replaced
   by measured output via delta reconciliation without double counting).
5. Realistic 20-turn multi-provider integration scenario with exact expected
   reconciliation across totals, models, providers, agents, days, and shares.
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import pricing, token_accounting, usage, usage_dashboard

TURN_USAGE = "Jarvis Turn Usage"
USETT = "Jarvis User Settings"
SESSION = "Jarvis Chat Session"
USER_P3 = "jarvis-phase3-test@example.test"


def _ensure_user(email: str) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Jarvis",
				"last_name": "Phase3Test",
				"enabled": 1,
				"send_welcome_email": 0,
				"user_type": "System User",
			}
		).insert(ignore_permissions=True)


def _cleanup() -> None:
	for name in frappe.get_all(TURN_USAGE, filters={"session_key": ["like", "agent:p3-%"]}, pluck="name"):
		frappe.delete_doc(TURN_USAGE, name, ignore_permissions=True, force=True)
	for name in frappe.get_all(USETT, filters={"user": USER_P3}, pluck="name"):
		frappe.delete_doc(USETT, name, ignore_permissions=True, force=True)
	for name in frappe.get_all(SESSION, filters={"user": USER_P3}, pluck="name"):
		frappe.delete_doc(SESSION, name, ignore_permissions=True, force=True)


class TestProviderAwarePricing(FrappeTestCase):
	def setUp(self):
		pricing.clear_pricing_cache()

	def test_subscription_usage_never_uses_openrouter_reference_estimates(self):
		mid = "gpt-6.2-sol"
		direct = dict(model_id=mid, tier="subscription", input_price_per_1m_usd=0, output_price_per_1m_usd=0)
		gateway = dict(
			model_id="openai/" + mid, tier="api_key", input_price_per_1m_usd=2, output_price_per_1m_usd=10
		)
		catalog = [
			{"provider_id": "openai", "models": [direct]},
			{"provider_id": "openrouter", "models": [gateway]},
		]
		row = frappe._dict(
			day=frappe.utils.today(),
			model=mid,
			profile_agent_id="",
			recorded_provider="openai",
			recorded_auth_mode="subscription",
			turns=1,
			tokens_in=1_000_000,
			tokens_out=100_000,
			cache_read=0,
			cache_write=0,
			cache_reported=0,
		)

		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=[row]),
			patch.object(usage_dashboard, "_collection_bounds", return_value=(None, None)),
			patch.object(usage_dashboard, "_available_agents", return_value=[]),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({}, {})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=catalog),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_P3, period="7d")
		self.assertIsNone(dash["totals"]["estimatedCostUsd"])
		self.assertEqual(dash["totals"]["costStatus"], "none")
		self.assertEqual(dash["totals"]["subscriptionTurns"], 1)
		self.assertEqual(dash["totals"]["apiEstimatedTurns"], 0)
		self.assertEqual(dash["totals"]["unpricedRecords"], 0)
		self.assertFalse(dash["pricing"]["hasOpenRouterReferenceRates"])
		self.assertEqual(dash["models"][0]["provider"], "openai")

	def test_same_model_id_under_two_providers_does_not_collide_regardless_of_order(self):
		cat_ab = [
			{
				"provider_id": "provider_a",
				"models": [
					{
						"model_id": "model-x",
						"tier": "api_key",
						"input_price_per_1m_usd": 2.0,
						"output_price_per_1m_usd": 8.0,
					}
				],
			},
			{
				"provider_id": "provider_b",
				"models": [
					{
						"model_id": "model-x",
						"tier": "api_key",
						"input_price_per_1m_usd": 4.0,
						"output_price_per_1m_usd": 12.0,
					}
				],
			},
		]
		cat_ba = list(reversed(cat_ab))

		for cat in (cat_ab, cat_ba):
			ra = pricing.resolve_model_pricing("model-x", provider="provider_a", catalog=cat)
			rb = pricing.resolve_model_pricing("model-x", provider="provider_b", catalog=cat)
			self.assertEqual(ra.input_per_1m, Decimal("2.0"))
			self.assertEqual(ra.output_per_1m, Decimal("8.0"))
			self.assertEqual(rb.input_per_1m, Decimal("4.0"))
			self.assertEqual(rb.output_per_1m, Decimal("12.0"))

			# Unknown provider on conflicting model-only match must NOT pick last in order
			r_unk = pricing.resolve_model_pricing("model-x", provider="other", catalog=cat)
			self.assertFalse(r_unk.is_priced)
			self.assertTrue(r_unk.ambiguous)

	def test_model_family_prefix_does_not_collide_and_versions_resolve_cleanly(self):
		cat = []
		r_4o = pricing.resolve_model_pricing("gpt-4o", provider="openai", catalog=cat)
		r_4o_mini = pricing.resolve_model_pricing("gpt-4o-mini", provider="openai", catalog=cat)
		r_4o_dated = pricing.resolve_model_pricing("gpt-4o-2024-08-06", provider="openai", catalog=cat)
		r_4o_mini_dated = pricing.resolve_model_pricing(
			"gpt-4o-mini-2024-07-18", provider="openai", catalog=cat
		)
		r_gpt4 = pricing.resolve_model_pricing("gpt-4", provider="openai", catalog=cat)

		self.assertEqual(r_4o.input_per_1m, Decimal("2.5"))
		self.assertEqual(r_4o_dated.input_per_1m, Decimal("2.5"))
		self.assertEqual(r_4o_mini.input_per_1m, Decimal("0.15"))
		self.assertEqual(r_4o_mini_dated.input_per_1m, Decimal("0.15"))
		# gpt-4 must NEVER inherit gpt-4o or gpt-4o-mini pricing
		self.assertFalse(r_gpt4.is_priced)

	def test_openrouter_vs_direct_provider_pricing_and_free_vs_local_unpriced(self):
		cat = [
			{
				"provider_id": "anthropic",
				"models": [
					{
						"model_id": "claude-sonnet-4-6",
						"tier": "api_key",
						"input_price_per_1m_usd": 3.0,
						"output_price_per_1m_usd": 15.0,
					}
				],
			},
			{
				"provider_id": "openrouter",
				"models": [
					{
						"model_id": "anthropic/claude-sonnet-4-6",
						"tier": "api_key",
						"input_price_per_1m_usd": 3.3,
						"output_price_per_1m_usd": 16.5,
					}
				],
			},
		]
		r_direct = pricing.resolve_model_pricing("claude-sonnet-4-6", provider="anthropic", catalog=cat)
		r_or = pricing.resolve_model_pricing(
			"anthropic/claude-sonnet-4-6", provider="openrouter", catalog=cat
		)
		r_or_unlisted = pricing.resolve_model_pricing("openai/gpt-5.5", provider="openrouter", catalog=cat)
		r_free = pricing.resolve_model_pricing(
			"meta-llama/llama-3.3:free", provider="openrouter", catalog=cat
		)
		r_local = pricing.resolve_model_pricing("llama3", provider="ollama", catalog=cat)

		self.assertEqual(r_direct.input_per_1m, Decimal("3.0"))
		self.assertEqual(r_or.input_per_1m, Decimal("3.3"))
		self.assertEqual(r_or.source, "gateway")
		# Unlisted OpenRouter model does NOT steal direct OpenAI fallback pricing
		self.assertFalse(r_or_unlisted.is_priced)
		self.assertTrue(r_free.is_free)
		self.assertEqual(r_free.input_per_1m, Decimal("0"))
		self.assertFalse(r_local.is_priced)

	def test_long_context_threshold_evaluated_per_request_not_after_aggregation(self):
		cat = [
			{
				"provider_id": "anthropic",
				"models": [
					{
						"model_id": "claude-sonnet-4-6",
						"tier": "api_key",
						"input_price_per_1m_usd": 3.0,
						"output_price_per_1m_usd": 15.0,
						"long_context_threshold": 100_000,
						"long_context_input_price_per_1m_usd": 6.0,
						"long_context_output_price_per_1m_usd": 22.5,
					}
				],
			}
		]
		# Two separate 80,000-token turns must each stay at standard $3/$15 (total 160k -> $0.48),
		# NOT trigger the >100k long-context $6/$22.5 tier!
		r_80k = pricing.resolve_model_pricing(
			"claude-sonnet-4-6", provider="anthropic", input_tokens=80_000, catalog=cat
		)
		r_150k = pricing.resolve_model_pricing(
			"claude-sonnet-4-6", provider="anthropic", input_tokens=150_000, catalog=cat
		)
		self.assertEqual(r_80k.input_per_1m, Decimal("3.0"))
		self.assertEqual(r_150k.input_per_1m, Decimal("6.0"))

	def test_custom_pricing_and_catalog_failure_fallback(self):
		custom = {
			("openai_compat", "my-custom-70b"): {
				"input_price_per_1m_usd": 0.9,
				"output_price_per_1m_usd": 1.8,
			}
		}
		r_custom = pricing.resolve_model_pricing(
			"my-custom-70b", provider="openai_compat", catalog=[], custom_prices=custom
		)
		self.assertEqual(r_custom.source, "custom")
		self.assertEqual(r_custom.input_per_1m, Decimal("0.9"))

		with patch("jarvis.admin_client.get_model_catalog", side_effect=RuntimeError("catalog down")):
			self.assertEqual(pricing.price_for_model("claude-sonnet-4"), (0.0, 0.0))
			r_fb = pricing.resolve_model_pricing("claude-sonnet-4-6", provider="anthropic")
			self.assertEqual(r_fb.source, "fallback")
			self.assertEqual(r_fb.input_per_1m, Decimal("3.0"))


class TestTokenAndCostAccounting(FrappeTestCase):
	def test_equivalent_normalized_consumption_for_included_vs_separate_cached_input(self):
		# Scenario A: provider reports total input=1000 with 400 cached included
		a = token_accounting.normalize_usage_payload(
			{
				"prompt_tokens": 1000,
				"prompt_tokens_details": {"cached_tokens": 400},
				"completion_tokens": 200,
			},
			provider="openai",
		)
		# Scenario B: gateway/provider reports uncached input=600 and separate cacheRead=400
		b = token_accounting.normalize_usage_payload(
			{"inputTokens": 600, "cacheRead": 400, "outputTokens": 200},
			provider="openai",
		)
		for res in (a, b):
			self.assertEqual(res.uncached_input_tokens, 600)
			self.assertEqual(res.cached_input_tokens, 400)
			self.assertEqual(res.output_tokens, 200)
			self.assertEqual(res.total_processed_tokens, 1200)
			self.assertEqual(res.displayed_tokens, 800)

	def test_reasoning_included_in_output_never_double_counted(self):
		res = token_accounting.normalize_usage_payload(
			{
				"inputTokens": 500,
				"outputTokens": 1000,
				"completion_tokens_details": {"reasoning_tokens": 600},
			},
			provider="openai",
		)
		self.assertEqual(res.output_tokens, 1000)
		self.assertEqual(res.reasoning_tokens, 600)
		self.assertTrue(res.reasoning_included_in_output)
		self.assertEqual(res.displayed_tokens, 1500)

		# Gemini raw candidatesTokenCount + thoughtsTokenCount (separate)
		gem = token_accounting.normalize_usage_payload(
			{"promptTokenCount": 500, "candidatesTokenCount": 400, "thoughtsTokenCount": 600},
			provider="google",
		)
		self.assertEqual(gem.output_tokens, 400)
		self.assertEqual(gem.reasoning_tokens, 600)
		self.assertFalse(gem.reasoning_included_in_output)
		self.assertEqual(gem.displayed_tokens, 1500)

	def test_rejects_negative_boolean_nan_and_inconsistent_counts(self):
		for bad in (-5, True, False, float("nan"), float("inf"), "1.5k"):
			self.assertIsNone(token_accounting.valid_token_count(bad))

		neg = token_accounting.normalize_usage_payload({"inputTokens": -10, "outputTokens": 50})
		self.assertTrue(neg.missing_usage)
		self.assertTrue(neg.inconsistent)

		inconsistent = token_accounting.normalize_usage_payload(
			{"prompt_tokens": 200, "prompt_tokens_details": {"cached_tokens": 500}, "completion_tokens": 50},
			provider="openai",
		)
		self.assertTrue(inconsistent.inconsistent)
		self.assertEqual(inconsistent.measurement_status, "inconsistent")

		zero = token_accounting.normalize_usage_payload({"inputTokens": 0, "outputTokens": 0})
		self.assertFalse(zero.missing_usage)
		self.assertEqual(zero.measurement_status, "valid_zero")

		cache_only = token_accounting.normalize_usage_payload(
			{"inputTokens": 0, "outputTokens": 0, "cacheRead": 500}
		)
		self.assertEqual(cache_only.measurement_status, "cache_only")

	def test_decimal_precision_across_10000_tiny_requests_and_partial_cache_pricing(self):
		# 10,000 tiny requests each costing $0.00015 (1000 in @ $0.15/1M) -> exact $1.50 total
		rates = pricing.ModelRates(
			provider="openai",
			model_id="gpt-4o-mini",
			input_per_1m=Decimal("0.15"),
			output_per_1m=Decimal("0.60"),
			cache_read_per_1m=Decimal("0.075"),
			cache_write_per_1m=Decimal("0"),
			source="catalog",
		)
		per_req = pricing.calculate_cost_decimal(uncached_input=1000, output=0, rates=rates)
		self.assertEqual(per_req.total_cost, Decimal("0.00015"))
		total = sum((per_req.total_cost for _ in range(10_000)), Decimal("0"))
		self.assertEqual(total, Decimal("1.50"))

		# Provider without cache pricing (e.g. moonshot without explicit cache rate):
		# uncached + output cost preserved, marked partial when cache tokens are present.
		partial_rates = pricing.ModelRates(
			provider="moonshot",
			model_id="kimi-k3",
			input_per_1m=Decimal("2.0"),
			output_per_1m=Decimal("8.0"),
			cache_read_per_1m=None,
			cache_write_per_1m=None,
			source="catalog",
		)
		bd = pricing.calculate_cost_decimal(
			uncached_input=500_000, output=100_000, cache_read=200_000, rates=partial_rates
		)
		self.assertEqual(bd.total_cost, Decimal("1.8"))
		self.assertEqual(bd.cost_status, "partial")
		self.assertTrue(bd.partial_component)


class TestReconciliationAndMultiProviderIntegration(FrappeTestCase):
	def setUp(self):
		self._orig_user = frappe.session.user
		frappe.set_user("Administrator")
		_ensure_user(USER_P3)
		_cleanup()
		frappe.db.commit()
		pricing.clear_pricing_cache()

	def tearDown(self):
		frappe.set_user("Administrator")
		_cleanup()
		frappe.db.commit()
		frappe.set_user(self._orig_user)

	def test_estimated_output_reconciled_by_delta_without_double_counting(self):
		skey = "agent:p3-reconcile"
		frappe.get_doc({"doctype": SESSION, "session_key": skey, "user": USER_P3}).insert(
			ignore_permissions=True
		)
		frappe.db.commit()
		run_id = f"p3-run-{frappe.generate_hash(length=8)}"
		cli_row = {
			"totalTokensFresh": True,
			"inputTokens": 100,
			"outputTokens": 2,
			"totalTokens": 200,
			"model": "claude-sonnet-4-6",
			"modelProvider": "anthropic",
			"agentRuntime": {"id": "claude-cli"},
		}
		outcome = usage.record_turn_usage(skey, cli_row, run_id=run_id, reply_chars=400)  # est out = 100
		self.assertEqual(outcome, usage.USAGE_RECORDED)

		# Now actual usage arrives: input=100, output=140 -> delta +40 output only!
		actual_row = {
			"key": skey,
			"lastRunId": run_id,
			"totalTokensFresh": True,
			"inputTokens": 100,
			"outputTokens": 140,
			"cacheRead": 50,
			"cacheWrite": 10,
			"reasoningTokens": 80,
		}
		rec1 = usage.reconcile_estimated_turn_usage(run_id, actual_row)
		self.assertEqual(rec1, usage.USAGE_RECORDED)

		# Replay must be an inert no-op (no double increment)
		rec2 = usage.reconcile_estimated_turn_usage(run_id, actual_row)
		self.assertEqual(rec2, usage.USAGE_VALID_ZERO)

		us = frappe.db.get_value(
			USETT,
			{"user": USER_P3},
			["month_input_tokens", "month_output_tokens", "month_tokens"],
			as_dict=True,
		)
		self.assertEqual(us.month_input_tokens, 100)
		self.assertEqual(us.month_output_tokens, 140)
		self.assertEqual(us.month_tokens, 240)

		tu = frappe.db.get_value(
			TURN_USAGE,
			{"run_id": run_id},
			["tokens_in", "tokens_out", "tokens_out_estimated", "cache_read", "cache_write"],
			as_dict=True,
		)
		self.assertEqual(tu.tokens_in, 100)
		self.assertEqual(tu.tokens_out, 140)
		self.assertEqual(tu.tokens_out_estimated, 0)
		self.assertEqual(tu.cache_read, 50)
		self.assertEqual(tu.cache_write, 10)

	def test_realistic_20_turn_multi_provider_reconciliation(self):
		"""Deterministic 20-scenario multi-provider integration fixture reconciling
		totals, cache, reasoning, partial pricing, models, providers, agents, and days."""
		from frappe.utils import add_days, today

		d0 = today()
		d1 = add_days(d0, -1)
		d2 = add_days(d0, -2)

		# Fixture catalog rates (distinct per provider, including OpenRouter vs direct Anthropic/OpenAI)
		fixture_catalog = [
			{
				"provider_id": "anthropic",
				"models": [
					{
						"model_id": "claude-sonnet-4-6",
						"tier": "api_key",
						"input_price_per_1m_usd": 3.0,
						"output_price_per_1m_usd": 15.0,
					}
				],
			},
			{
				"provider_id": "openai",
				"models": [
					{
						"model_id": "gpt-4o",
						"tier": "api_key",
						"input_price_per_1m_usd": 2.5,
						"output_price_per_1m_usd": 10.0,
					},
					{
						"model_id": "o3-mini",
						"tier": "api_key",
						"input_price_per_1m_usd": 1.1,
						"output_price_per_1m_usd": 4.4,
					},
				],
			},
			{
				"provider_id": "google",
				"models": [
					{
						"model_id": "gemini-2.5-pro",
						"tier": "api_key",
						"input_price_per_1m_usd": 1.25,
						"output_price_per_1m_usd": 10.0,
					}
				],
			},
			{
				"provider_id": "deepseek",
				"models": [
					{
						"model_id": "deepseek-flash",
						"tier": "api_key",
						"input_price_per_1m_usd": 0.27,
						"output_price_per_1m_usd": 1.1,
					}
				],
			},
			{
				"provider_id": "openrouter",
				"models": [
					{
						"model_id": "anthropic/claude-sonnet-4-6",
						"tier": "api_key",
						"input_price_per_1m_usd": 3.3,
						"output_price_per_1m_usd": 16.5,
						"cache_read_price_per_1m_usd": 0.33,
						"cache_write_price_per_1m_usd": 4.125,
					},
					{
						"model_id": "openai/gpt-4o",
						"tier": "api_key",
						"input_price_per_1m_usd": 2.75,
						"output_price_per_1m_usd": 11.0,
						"cache_read_price_per_1m_usd": 1.375,
						"cache_write_price_per_1m_usd": 0.0,
					},
				],
			},
			{
				"provider_id": "moonshot",
				"models": [
					{
						"model_id": "kimi-k3",
						"tier": "api_key",
						"input_price_per_1m_usd": 2.0,
						"output_price_per_1m_usd": 8.0,
					}
				],
			},
		]

		# 20 representative scenarios mapped as grouped rows to exercise dashboard math
		# deterministically regardless of unmigrated DB column availability.
		scenario_rows = [
			# 1. Direct Claude API with cache read & write
			frappe._dict(
				day=d0,
				model="claude-sonnet-4-6",
				profile_agent_id="",
				recorded_provider="anthropic",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=100_000,
				tokens_out=20_000,
				cache_read=200_000,
				cache_write=50_000,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 2. Claude subscription request (never receives estimated API cost)
			frappe._dict(
				day=d0,
				model="claude-sonnet-4-6",
				profile_agent_id="",
				recorded_provider="anthropic",
				recorded_auth_mode="subscription",
				turns=1,
				tokens_in=50_000,
				tokens_out=10_000,
				cache_read=0,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 3. Direct OpenAI request with cached input (50% cache discount on gpt-4o)
			frappe._dict(
				day=d0,
				model="gpt-4o",
				profile_agent_id="",
				recorded_provider="openai",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=80_000,
				tokens_out=20_000,
				cache_read=100_000,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 4. Reasoning model request (o3-mini, reasoning included in output)
			frappe._dict(
				day=d0,
				model="o3-mini",
				profile_agent_id="role-erp",
				recorded_provider="openai",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=40_000,
				tokens_out=30_000,
				cache_read=0,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=20_000,
				reasoning_reported=1,
				reasoning_included_in_output=1,
				missing_turns=0,
				estimated_turns=0,
			),
			# 5. ChatGPT subscription request (never receives estimated API cost)
			frappe._dict(
				day=d0,
				model="gpt-4o",
				profile_agent_id="",
				recorded_provider="openai",
				recorded_auth_mode="subscription",
				turns=1,
				tokens_in=20_000,
				tokens_out=5_000,
				cache_read=0,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 6. Gemini request
			frappe._dict(
				day=d1,
				model="gemini-2.5-pro",
				profile_agent_id="role-hr",
				recorded_provider="google",
				turns=1,
				tokens_in=60_000,
				tokens_out=15_000,
				cache_read=40_000,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=5_000,
				reasoning_reported=1,
				reasoning_included_in_output=1,
				missing_turns=0,
				estimated_turns=0,
			),
			# 7. DeepSeek request with cache hit
			frappe._dict(
				day=d1,
				model="deepseek-flash",
				profile_agent_id="role-hr",
				recorded_provider="deepseek",
				turns=1,
				tokens_in=100_000,
				tokens_out=50_000,
				cache_read=300_000,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 8. OpenRouter-routed Claude request (uses OpenRouter rate, NOT direct Anthropic rate)
			frappe._dict(
				day=d1,
				model="anthropic/claude-sonnet-4-6",
				profile_agent_id="",
				recorded_provider="openrouter",
				turns=1,
				tokens_in=100_000,
				tokens_out=10_000,
				cache_read=50_000,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 9. OpenRouter-routed OpenAI request
			frappe._dict(
				day=d1,
				model="openai/gpt-4o",
				profile_agent_id="",
				recorded_provider="openrouter",
				turns=1,
				tokens_in=40_000,
				tokens_out=10_000,
				cache_read=0,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 10. Moonshot/Kimi request (no cache used -> complete pricing)
			frappe._dict(
				day=d1,
				model="kimi-k3",
				profile_agent_id="",
				recorded_provider="moonshot",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=50_000,
				tokens_out=10_000,
				cache_read=0,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 11. Local Ollama request without pricing (unpriced)
			frappe._dict(
				day=d2,
				model="llama3",
				profile_agent_id="",
				recorded_provider="ollama",
				recorded_auth_mode="local",
				turns=1,
				tokens_in=50_000,
				tokens_out=10_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 12. Custom OpenAI-compatible model without pricing (unpriced)
			frappe._dict(
				day=d2,
				model="custom-qwen-32b",
				profile_agent_id="",
				recorded_provider="openai_compat",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=30_000,
				tokens_out=10_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 13. Explicitly free model ($0.00)
			frappe._dict(
				day=d2,
				model="meta-llama/llama-3.3-70b:free",
				profile_agent_id="",
				recorded_provider="openrouter",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=40_000,
				tokens_out=10_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 14. Unknown model (unpriced)
			frappe._dict(
				day=d2,
				model="unknown-future-x",
				profile_agent_id="",
				recorded_provider="other",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=10_000,
				tokens_out=5_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 15. Estimated-output request
			frappe._dict(
				day=d2,
				model="claude-sonnet-4-6",
				profile_agent_id="",
				recorded_provider="anthropic",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=10_000,
				tokens_out=2_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=1,
			),
			# 16. Background agent request
			frappe._dict(
				day=d2,
				model="gpt-4o",
				profile_agent_id="role-ap",
				recorded_provider="openai",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=25_000,
				tokens_out=5_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 17. Tool-assisted request (1 turn with multiple tool calls)
			frappe._dict(
				day=d2,
				model="claude-sonnet-4-6",
				profile_agent_id="role-erp",
				recorded_provider="anthropic",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=30_000,
				tokens_out=8_000,
				cache_read=10_000,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 18. Retried request (counted once)
			frappe._dict(
				day=d2,
				model="gpt-4o",
				profile_agent_id="",
				recorded_provider="openai",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=10_000,
				tokens_out=2_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 19. Fallback model execution (attributed to actual answering model gemini-2.5-pro)
			frappe._dict(
				day=d2,
				model="gemini-2.5-pro",
				profile_agent_id="",
				recorded_provider="google",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=20_000,
				tokens_out=4_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 20. Missing-usage record
			frappe._dict(
				day=d2,
				model="gpt-4o",
				profile_agent_id="",
				recorded_provider="openai",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=0,
				tokens_out=0,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=1,
				estimated_turns=0,
			),
		]

		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=scenario_rows),
			patch.object(
				usage_dashboard,
				"_available_agents",
				return_value=[
					{"id": "full", "label": "Main Assistant"},
					{"id": "role-ap", "label": "AP"},
					{"id": "role-erp", "label": "ERP"},
					{"id": "role-hr", "label": "HR"},
				],
			),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({d0: 5, d1: 5, d2: 10}, {})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=fixture_catalog),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_P3, period="7d")

		t = dash["totals"]
		# Exact token sums across all 20 scenarios:
		# uncachedInput = 865,000; cacheCreation = 50,000; output = 236,000; cachedInput = 700,000
		# reasoningTokens = 25,000 (included in output); displayedTokens = 1,151,000; processedTokens = 1,851,000
		self.assertEqual(t["turns"], 20)
		self.assertEqual(t["uncachedInput"], 865_000)
		self.assertEqual(t["cacheCreation"], 50_000)
		self.assertEqual(t["output"], 236_000)
		self.assertEqual(t["cachedInput"], 700_000)
		self.assertEqual(t["reasoningTokens"], 25_000)
		self.assertEqual(t["displayedTokens"], 1_151_000)
		self.assertEqual(t["processedTokens"], 1_851_000)
		self.assertEqual(t["estimatedOutputTurns"], 1)
		self.assertEqual(t["missingUsageTurns"], 1)
		self.assertEqual(t["subscriptionTurns"], 2)
		self.assertEqual(t["apiKeyTurns"], 17)
		self.assertEqual(t["apiEstimatedTurns"], 17)
		self.assertEqual(t["unpricedRecords"], 2)
		self.assertEqual(t["pricedRecords"], 15)
		self.assertEqual(t["costStatus"], "partial")
		self.assertEqual(dash["pricing"]["unpricedModelCount"], 2)
		self.assertTrue(dash["pricing"]["hasMixedAuthModes"])

		# Independent expected cost calculation (excludes subscription scenarios #2 and #5):
		# 1. claude-sonnet-4-6 (anth): 0.8475
		# 2. claude-sonnet-4-6 (subscription): excluded
		# 3. gpt-4o (openai): 0.525
		# 4. o3-mini (openai): 0.176
		# 5. gpt-4o (subscription): excluded
		# 6. gemini-2.5-pro: 0.230
		# 7. deepseek-flash: 0.0901
		# 8. anthropic/claude-sonnet-4-6 (openrouter): 0.5115
		# 9. openai/gpt-4o (openrouter): 0.22
		# 10. kimi-k3 (moonshot): 0.18
		# 11-14: 0 (local / unpriced / free)
		# 15. claude-sonnet-4-6 (anth): 0.06
		# 16. gpt-4o (openai): 0.1125
		# 17. claude-sonnet-4-6 (anth): 0.213
		# 18. gpt-4o (openai): 0.045
		# 19. gemini-2.5-pro: 0.065
		# 20. gpt-4o missing: 0
		# Total expected cost = 3.2756 USD
		self.assertAlmostEqual(t["estimatedCostUsd"], 3.2756, places=6)

		# Reconcile daily, model, and agent totals against overall totals
		self.assertEqual(sum(d["displayedTokens"] for d in dash["daily"]), t["displayedTokens"])
		self.assertEqual(sum(m["displayedTokens"] for m in dash["models"]), t["displayedTokens"])
		self.assertEqual(sum(a["displayedTokens"] for a in dash["agents"]), t["displayedTokens"])

		self.assertAlmostEqual(
			sum(d["estimatedCostUsd"] or 0.0 for d in dash["daily"]), t["estimatedCostUsd"], places=6
		)
		self.assertAlmostEqual(
			sum(m["estimatedCostUsd"] or 0.0 for m in dash["models"]), t["estimatedCostUsd"], places=6
		)
		self.assertAlmostEqual(
			sum(a["estimatedCostUsd"] or 0.0 for a in dash["agents"]), t["estimatedCostUsd"], places=6
		)

		# Shares reconcile cleanly without mixing denominators
		self.assertAlmostEqual(sum(m["tokenShare"] for m in dash["models"]), 1.0, places=6)
		self.assertAlmostEqual(sum(a["tokenShare"] for a in dash["agents"]), 1.0, places=6)
		for m in dash["models"]:
			if m["estimatedCostUsd"] is None:
				self.assertIsNone(m["costShare"])


class TestHistoricalPricingPermissionsAndFiltering(FrappeTestCase):
	"""Covers historical price snapshots across catalog changes, filtering &
	timezone/date boundaries, non-USD currency isolation, transcript extraction,
	and bounded SQL query behavior."""

	def setUp(self):
		self._orig_user = frappe.session.user
		frappe.set_user("Administrator")
		_ensure_user(USER_P3)
		_cleanup()
		frappe.db.commit()
		pricing.clear_pricing_cache()

	def tearDown(self):
		frappe.set_user("Administrator")
		_cleanup()
		frappe.db.commit()
		frappe.set_user(self._orig_user)

	def test_historical_snapshot_preserved_when_catalog_price_changes(self):
		today = frappe.utils.nowdate()
		d_jan = (frappe.utils.getdate(today) - frappe.utils.datetime.timedelta(days=2)).isoformat()
		d_feb = (frappe.utils.getdate(today) - frappe.utils.datetime.timedelta(days=1)).isoformat()

		feb_catalog = [
			{
				"provider_id": "openai",
				"models": [
					{
						"model_id": "gpt-4o",
						"tier": "api_key",
						"input_price_per_1m_usd": 4.0,
						"output_price_per_1m_usd": 12.0,
					}
				],
			}
		]
		rows = [
			# Historical snapshot recorded in Jan at $2/$8 per 1M
			frappe._dict(
				day=d_jan,
				model="gpt-4o",
				profile_agent_id="",
				recorded_provider="openai",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=500_000,
				tokens_out=250_000,
				cache_read=0,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
				pricing_recorded=1,
				price_source="catalog",
				price_currency="USD",
				input_price_per_1m=2.0,
				output_price_per_1m=8.0,
				cache_read_price_per_1m=None,
				cache_write_price_per_1m=None,
			),
			# Un-snapshotted legacy API-key row falls back to current $4/$12 catalog rate
			frappe._dict(
				day=d_feb,
				model="gpt-4o",
				profile_agent_id="",
				recorded_provider="openai",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=500_000,
				tokens_out=250_000,
				cache_read=0,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
				pricing_recorded=0,
			),
		]
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=rows),
			patch.object(
				usage_dashboard, "_available_agents", return_value=[{"id": "full", "label": "Main"}]
			),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({d_jan: 1, d_feb: 1}, {})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=feb_catalog),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_P3, period="7d")

		# Jan cost = 0.5*2 + 0.25*8 = 3.0; Feb cost = 0.5*4 + 0.25*12 = 5.0; Total = 8.0
		by_day = {d["date"]: d for d in dash["daily"]}
		self.assertAlmostEqual(by_day[d_jan]["estimatedCostUsd"], 3.0, places=6)
		self.assertAlmostEqual(by_day[d_feb]["estimatedCostUsd"], 5.0, places=6)
		self.assertAlmostEqual(dash["totals"]["estimatedCostUsd"], 8.0, places=6)
		self.assertTrue(dash["pricing"]["hasHistoricalRates"])
		self.assertTrue(dash["pricing"]["hasCurrentRateEstimates"])

	def test_legacy_unpriced_group_does_not_cross_long_context_threshold(self):
		today = frappe.utils.nowdate()
		catalog = [
			{
				"provider_id": "anthropic",
				"models": [
					{
						"model_id": "claude-sonnet-4-6",
						"tier": "api_key",
						"input_price_per_1m_usd": 3.0,
						"output_price_per_1m_usd": 15.0,
						"long_context_threshold_tokens": 100_000,
						"long_context_input_price_per_1m_usd": 6.0,
						"long_context_output_price_per_1m_usd": 22.5,
					}
				],
			}
		]
		# Two 80k-token turns grouped together (sum = 160k, per-turn = 80k < 100k threshold)
		rows = [
			frappe._dict(
				day=today,
				model="claude-sonnet-4-6",
				profile_agent_id="",
				recorded_provider="anthropic",
				recorded_auth_mode="api_key",
				turns=2,
				tokens_in=160_000,
				tokens_out=20_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
				pricing_recorded=0,
			)
		]
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=rows),
			patch.object(
				usage_dashboard, "_available_agents", return_value=[{"id": "full", "label": "Main"}]
			),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({today: 2}, {})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=catalog),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_P3, period="7d")

		# Standard rate applies (160k * $3 + 20k * $15 = $0.78), and multi-turn group
		# exceeding threshold flags approximate long-context status rather than "complete".
		self.assertAlmostEqual(dash["totals"]["estimatedCostUsd"], 0.78, places=6)
		self.assertEqual(dash["totals"]["costStatus"], "partial")
		self.assertTrue(dash["pricing"]["hasApproximateLongContext"])

	def test_non_usd_currency_snapshot_not_added_to_usd_and_provider_cost_preserved(self):
		today = frappe.utils.nowdate()
		rows = [
			frappe._dict(
				day=today,
				model="mistral-large",
				profile_agent_id="",
				recorded_provider="mistral",
				turns=1,
				tokens_in=100_000,
				tokens_out=10_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
				pricing_recorded=1,
				price_source="catalog",
				price_currency="EUR",
				input_price_per_1m=2.0,
				output_price_per_1m=6.0,
				provider_cost_count=0,
				provider_cost_usd=None,
			),
			frappe._dict(
				day=today,
				model="openrouter/auto",
				profile_agent_id="",
				recorded_provider="openrouter",
				turns=1,
				tokens_in=50_000,
				tokens_out=5_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
				pricing_recorded=0,
				provider_cost_count=1,
				provider_cost_usd=0.0425,
			),
		]
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=rows),
			patch.object(
				usage_dashboard, "_available_agents", return_value=[{"id": "full", "label": "Main"}]
			),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({today: 2}, {})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_P3, period="7d")

		# EUR row must NOT convert/merge into USD; OpenRouter provider-reported USD cost stays separate
		# from estimatedCostUsd so API estimates and provider-reported charges never mix silently.
		self.assertIsNone(dash["totals"]["estimatedCostUsd"])
		self.assertAlmostEqual(dash["totals"]["providerReportedCostUsd"], 0.0425, places=6)
		self.assertAlmostEqual(dash["pricing"]["providerReportedCostUsd"], 0.0425, places=6)
		self.assertEqual(dash["pricing"]["nonUsdCurrencies"], ["EUR"])
		self.assertTrue(dash["pricing"]["hasProviderReportedCost"])

	def test_sum_run_transcript_usage_extracts_reasoning_cache_and_provider_cost(self):
		from jarvis.tests._gateway_fixtures import synthetic_runtime_profile, transcript_message

		messages = [
			{
				**transcript_message("assistant", "", seq=5),
				"model": "claude-sonnet-4-6",
				"provider": "openrouter",
				"usage": {
					"input": 1000,
					"output": 400,
					"cacheRead": 500,
					"cacheWrite": 100,
					"outputTokensDetails": {"reasoningTokens": 250},
					"serviceTier": "priority",
					"cost": {"total": 0.0123, "currency": "USD"},
				},
			}
		]
		with synthetic_runtime_profile():
			res = usage.sum_run_transcript_usage(messages, min_seq=1, max_seq=10)
		self.assertIsNotNone(res)
		self.assertEqual(res["cacheRead"], 500)
		self.assertEqual(res["cacheWrite"], 100)
		self.assertEqual(res["reasoningTokens"], 250)
		self.assertTrue(res["reasoningIncludedInOutput"])
		self.assertEqual(res["serviceTier"], "priority")
		self.assertAlmostEqual(float(res["costUsd"]), 0.0123, places=6)

	def test_permissions_agent_aliases_and_date_boundaries(self):
		from jarvis.chat import api as chat_api

		# Non-admin requesting workspace scope is downgraded to owner-scoped ("me")
		frappe.set_user(USER_P3)
		with (
			patch("jarvis.chat.api.require_jarvis_access", return_value=USER_P3),
			patch("jarvis.chat.usage_dashboard.has_jarvis_admin_access", return_value=False),
			patch.object(usage_dashboard, "_turn_groups", return_value=[]),
			patch.object(usage_dashboard, "_available_agents", return_value=[]),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({}, {})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
		):
			dash_member = chat_api.get_usage_dashboard(period="7d", scope="workspace")
		self.assertEqual(dash_member["scope"], "me")

		# Leap day / year transition / month-end grouping and empty dataset
		for anchor_str in ("2024-02-29", "2024-12-31", "2025-01-31"):
			with (
				patch("frappe.utils.today", return_value=anchor_str),
				patch("frappe.utils.nowdate", return_value=anchor_str),
				patch.object(usage_dashboard, "_turn_groups", return_value=[]),
				patch.object(
					usage_dashboard, "_available_agents", return_value=[{"id": "full", "label": "Main"}]
				),
				patch.object(usage_dashboard, "_messages_by_day", return_value=({}, {})),
				patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
				patch.object(usage_dashboard, "_collection_bounds", return_value=(None, None)),
				patch.object(usage_dashboard, "_legacy_monthly_summary", return_value=None),
				patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
				patch("jarvis.admin_client.get_model_catalog", return_value=[]),
				patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=True),
			):
				dash = usage_dashboard.build_usage_dashboard(
					user=USER_P3, period="7d", scope="workspace", agent_id="main"
				)
			self.assertEqual(len(dash["daily"]), 7)
			self.assertEqual(dash["daily"][-1]["date"], anchor_str)
			self.assertEqual(dash["totals"]["costStatus"], "none")
			self.assertEqual(dash["totals"]["processedTokens"], 0)
			self.assertEqual(dash["agentId"], "full")
			self.assertFalse(dash["agentUnavailable"])

		# Unknown agent marks agentUnavailable and invalid period safely defaults to 30d
		self.assertEqual(usage_dashboard._parse_agent_filter("role-does-not-exist"), "role-does-not-exist")
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=[]),
			patch.object(usage_dashboard, "_available_agents", return_value=[]),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({}, {})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash_bad_period = usage_dashboard.build_usage_dashboard(
				user=USER_P3, period="365d", agent_id="role-does-not-exist"
			)
		self.assertEqual(dash_bad_period["period"], "30d")
		self.assertIsNone(dash_bad_period["agentId"])
		self.assertTrue(dash_bad_period["agentUnavailable"])

	def test_write_turn_usage_row_populates_phase3_snapshot_when_columns_present(self):
		_ensure_user(USER_P3)
		inserted = {}

		cat = [
			{
				"provider_id": "anthropic",
				"models": [
					{
						"model_id": "claude-sonnet-4-6",
						"tier": "api_key",
						"input_price_per_1m_usd": 3.0,
						"output_price_per_1m_usd": 15.0,
						"cache_read_price_per_1m_usd": 0.3,
						"cache_write_price_per_1m_usd": 3.75,
					}
				],
			}
		]
		row = {
			"model": "claude-sonnet-4-6",
			"modelProvider": "anthropic",
			"answeredModel": "claude-sonnet-4-6",
			"answeredModelProvider": "anthropic",
			"cacheRead": 5_000,
			"cacheWrite": 1_000,
			"reasoningTokens": 500,
			"outputIncludedReasoning": True,
			"serviceTier": "standard",
		}
		session = {"user": USER_P3, "profile_agent_id": "role-erp"}
		with (
			patch("frappe.db.has_column", return_value=True),
			patch.object(
				usage, "_insert_turn_usage_row", side_effect=lambda payload: inserted.update(payload)
			),
			patch("jarvis.admin_client.get_model_catalog", return_value=cat),
		):
			usage._write_turn_usage_row(
				"agent:p3-write",
				row,
				"run-p3-write",
				10_000,
				2_000,
				session,
			)
		self.assertEqual(inserted["recorded_provider"], "anthropic")
		self.assertEqual(inserted["reasoning_tokens"], 500)
		self.assertEqual(inserted["reasoning_reported"], 1)
		self.assertEqual(inserted["pricing_recorded"], 1)
		self.assertEqual(inserted["price_source"], "catalog")
		self.assertEqual(inserted["price_currency"], "USD")
		self.assertAlmostEqual(inserted["input_price_per_1m"], 3.0)
		self.assertAlmostEqual(inserted["cache_read_price_per_1m"], 0.3)

	def test_dashboard_db_query_count_bounded_no_n_plus_1(self):
		_ensure_user(USER_P3)
		# Load the settings doc and doctype metadata first: a cold cache adds dozens of
		# one-time metadata queries that say nothing about an N+1 in the dashboard.
		frappe.get_cached_doc("Jarvis Settings")
		frappe.get_meta(usage.MODEL_USAGE)
		with (
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
			self.assertQueryCount(25),
		):
			usage_dashboard.build_usage_dashboard(user=USER_P3, period="30d", scope="me")


class TestPhase31AuditFixes(FrappeTestCase):
	"""Direct regression suite for every finding identified during the Phase 3 audit."""

	def setUp(self):
		self._orig_user = frappe.session.user
		frappe.set_user("Administrator")
		_ensure_user(USER_P3)
		_cleanup()
		frappe.db.commit()
		pricing.clear_pricing_cache()

	def tearDown(self):
		frappe.set_user("Administrator")
		_cleanup()
		frappe.db.commit()
		frappe.set_user(self._orig_user)

	def test_mixed_included_and_separate_reasoning_tokens_never_double_counted(self):
		today = frappe.utils.nowdate()
		rows = [
			frappe._dict(
				day=today,
				model="o3-mini",
				profile_agent_id="",
				recorded_provider="openai",
				turns=1,
				tokens_in=0,
				tokens_out=100,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=40,
				reasoning_reported=1,
				reasoning_included_in_output=1,
				missing_turns=0,
				estimated_turns=0,
			),
			frappe._dict(
				day=today,
				model="gemini-2.5-pro",
				profile_agent_id="",
				recorded_provider="google",
				turns=1,
				tokens_in=0,
				tokens_out=100,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=15,
				reasoning_reported=1,
				reasoning_included_in_output=0,
				missing_turns=0,
				estimated_turns=0,
			),
		]
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=rows),
			patch.object(usage_dashboard, "_available_agents", return_value=[]),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({today: 2}, {})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_P3, period="7d")

		t = dash["totals"]
		# Output=200 + additional reasoning=15 => 215 (NEVER 255!)
		self.assertEqual(t["output"], 200)
		self.assertEqual(t["reasoningTokens"], 55)
		self.assertEqual(t["additionalReasoningTokens"], 15)
		self.assertIsNone(t["reasoningIncludedInOutput"])
		self.assertEqual(t["displayedTokens"], 215)

	def test_missing_output_pricing_marked_partial_never_free(self):
		cat = [
			{
				"provider_id": "custom_cloud",
				"models": [
					{
						"model_id": "partial-model",
						"tier": "api_key",
						"input_price_per_1m_usd": 2.0,
						"output_price_per_1m_usd": None,
					}
				],
			}
		]
		rates = pricing.resolve_model_pricing("partial-model", provider="custom_cloud", catalog=cat)
		self.assertEqual(rates.input_per_1m, Decimal("2.0"))
		self.assertIsNone(rates.output_per_1m)

		bd = pricing.calculate_cost_decimal(uncached_input=1_000_000, output=1_000_000, rates=rates)
		self.assertEqual(bd.total_cost, Decimal("2.0"))
		self.assertEqual(bd.cost_status, "partial")
		self.assertTrue(bd.partial_component)
		self.assertIn("output", bd.missing_components)

		# Output=1M @ unknown -> unavailable (NOT $0)
		bd_only_out = pricing.calculate_cost_decimal(uncached_input=0, output=1_000_000, rates=rates)
		self.assertIsNone(bd_only_out.total_cost)
		self.assertEqual(bd_only_out.cost_status, "unavailable")

		today = frappe.utils.nowdate()
		rows = [
			frappe._dict(
				day=today,
				model="partial-model",
				profile_agent_id="",
				recorded_provider="custom_cloud",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=1_000_000,
				tokens_out=1_000_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
				pricing_recorded=0,
			)
		]
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=rows),
			patch.object(usage_dashboard, "_available_agents", return_value=[]),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({today: 1}, {})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=cat),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_P3, period="7d")
		self.assertAlmostEqual(dash["totals"]["estimatedCostUsd"], 2.0, places=6)
		self.assertEqual(dash["totals"]["costStatus"], "partial")

	def test_long_context_threshold_tokens_field_and_service_tier_pricing(self):
		cat = [
			{
				"provider_id": "openai",
				"models": [
					{
						"model_id": "gpt-4o",
						"tier": "api_key",
						"input_price_per_1m_usd": 2.5,
						"output_price_per_1m_usd": 10.0,
						"long_context_threshold_tokens": 100_000,
						"long_context_input_price_per_1m_usd": 5.0,
						"long_context_output_price_per_1m_usd": 15.0,
						"service_tiers": {
							"batch": {"multiplier": 0.5},
						},
					}
				],
			}
		]
		r_lc = pricing.resolve_model_pricing("gpt-4o", provider="openai", input_tokens=150_000, catalog=cat)
		self.assertEqual(r_lc.input_per_1m, Decimal("5.0"))

		r_batch = pricing.resolve_model_pricing(
			"gpt-4o", provider="openai", service_tier="batch", input_tokens=10_000, catalog=cat
		)
		self.assertEqual(r_batch.input_per_1m, Decimal("1.25"))
		self.assertEqual(r_batch.output_per_1m, Decimal("5.0"))
		self.assertFalse(r_batch.service_tier_unpriced)

		r_priority = pricing.resolve_model_pricing(
			"gpt-4o", provider="openai", service_tier="priority", input_tokens=10_000, catalog=cat
		)
		self.assertTrue(r_priority.service_tier_unpriced)
		bd_prio = pricing.calculate_cost_decimal(uncached_input=10_000, output=10_000, rates=r_priority)
		self.assertEqual(bd_prio.cost_status, "partial")

	def test_reconcile_updates_period_tokens_and_triggers_from_snapshot_sweep(self):
		_ensure_user(USER_P3)
		now = frappe.utils.now_datetime()
		day_key = usage.current_period_key("Daily", now)
		doc = usage.get_or_create_user_settings(USER_P3)
		frappe.db.set_value(
			USETT,
			doc.name,
			{"limit_period": "Daily", "period_key": day_key, "period_tokens": 0},
			update_modified=False,
		)
		frappe.get_doc(
			{
				"doctype": SESSION,
				"session_key": "agent:p3-reconcile-sweep",
				"user": USER_P3,
				"chat_device_id": "test",
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()

		cli_row = {
			"key": "agent:p3-reconcile-sweep",
			"model": "claude-sonnet-4-6",
			"modelProvider": "anthropic",
			"agentRuntime": {"id": "claude-cli"},
			"totalTokensFresh": True,
			"inputTokens": 200,
			"outputTokens": 2,
		}
		usage.record_turn_usage("agent:p3-reconcile-sweep", cli_row, run_id="run-p3-sweep-1", reply_chars=400)
		# Initial period_tokens = 200 + 100 = 300
		self.assertEqual(frappe.db.get_value(USETT, {"user": USER_P3}, "period_tokens"), 300)

		# Gateway sweep delivers authoritative fresh totals matching lastRunId
		usage.refresh_session_snapshots(
			[
				{
					"key": "agent:p3-reconcile-sweep",
					"lastRunId": "run-p3-sweep-1",
					"model": "claude-sonnet-4-6",
					"modelProvider": "anthropic",
					"totalTokensFresh": True,
					"totalTokens": 650,
					"inputTokens": 400,
					"outputTokens": 250,
				}
			]
		)
		# Reconciled delta = (400-200) + (250-100) = +350 -> period_tokens = 650
		self.assertEqual(frappe.db.get_value(USETT, {"user": USER_P3}, "period_tokens"), 650)
		self.assertEqual(
			frappe.db.get_value("Jarvis Turn Usage", {"run_id": "run-p3-sweep-1"}, "tokens_out_estimated"),
			0,
		)

		# Idempotent second sweep never double counts
		usage.refresh_session_snapshots(
			[
				{
					"key": "agent:p3-reconcile-sweep",
					"lastRunId": "run-p3-sweep-1",
					"model": "claude-sonnet-4-6",
					"modelProvider": "anthropic",
					"totalTokensFresh": True,
					"totalTokens": 650,
					"inputTokens": 400,
					"outputTokens": 250,
				}
			]
		)
		self.assertEqual(frappe.db.get_value(USETT, {"user": USER_P3}, "period_tokens"), 650)

	def test_provider_cost_currency_provenance_and_auxiliary_usage(self):
		# Non-USD or ambiguous cost.total must NOT be treated as USD
		self.assertIsNone(
			token_accounting.extract_provider_cost_usd(
				{"cost": {"total": 0.5, "currency": "EUR"}}, provider="openrouter"
			)
		)
		self.assertIsNone(
			token_accounting.extract_provider_cost_usd({"cost": {"total": 0.5}}, provider="unknown_gateway")
		)
		self.assertEqual(
			token_accounting.extract_provider_cost_usd({"cost": {"total": 0.012}}, provider="openrouter"),
			Decimal("0.012"),
		)

		# Auxiliary usage helper writes attributed Jarvis Turn Usage row without inflating user counters
		inserted = {}
		with patch.object(
			usage, "_insert_turn_usage_row", side_effect=lambda payload: inserted.update(payload)
		):
			usage.record_auxiliary_usage(
				{
					"prompt_tokens": 1200,
					"completion_tokens": 150,
					"prompt_tokens_details": {"cached_tokens": 200},
				},
				feature="title",
				model="google/gemini-2.5-flash-lite",
				provider="openrouter",
				user=USER_P3,
				run_id="p3-test-aux-execution",
			)
		self.assertEqual(inserted["profile_agent_id"], "aux:title")
		self.assertEqual(inserted["tokens_in"], 1000)
		self.assertEqual(inserted["tokens_out"], 150)
		self.assertEqual(inserted["cache_read"], 200)
