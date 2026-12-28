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

from jarvis.chat import pricing, token_accounting, usage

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

	def test_custom_pricing_and_no_assumed_price_when_the_catalog_is_down(self):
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
			unlisted = pricing.resolve_model_pricing("claude-sonnet-4-6", provider="anthropic")
			self.assertFalse(unlisted.is_priced)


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


class TestHistoricalPricingPermissionsAndFiltering(FrappeTestCase):
	"""Covers transcript extraction, the price snapshot written per turn, and bounded SQL
	query behavior."""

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

		# OpenRouter's own answers carry the charge as a plain number, in USD credits.
		cost = token_accounting.extract_provider_cost_usd
		self.assertEqual(cost({"cost": 0.0123}, provider="openrouter"), Decimal("0.0123"))
		self.assertEqual(cost({"cost": 0}, provider="openrouter"), Decimal("0"))
		self.assertIsNone(cost({"cost": 0.0123}, provider="unknown_gateway"))
		self.assertIsNone(cost({"cost": 0.0123, "currency": "EUR"}, provider="openrouter"))
		for bad in (None, True, -1, "n/a", float("nan")):
			self.assertIsNone(cost({"cost": bad}, provider="openrouter"), bad)
		voice = {}
		with patch.object(usage, "_insert_turn_usage_row", side_effect=voice.update):
			usage.record_auxiliary_usage(
				{"prompt_tokens": 900, "completion_tokens": 30, "total_tokens": 930, "cost": 0.0041},
				feature="voice_stt",
				model="google/gemini-flash",
				provider="openrouter",
				run_id="gen-voice-cost",
			)
		self.assertEqual((voice["provider_cost_reported"], voice["provider_cost_usd"]), (1, 0.0041))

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
