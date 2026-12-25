"""Reconciliation invariants independent of a site's installed schema."""

from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from jarvis.chat import pricing, usage


class TestReconciliationSafety(TestCase):
	def setUp(self):
		self.turn = frappe._dict(
			name="estimate",
			user="test",
			session_key="session",
			model="fixture",
			day="2026-12-20",
			tokens_in=100,
			tokens_out=500,
			tokens_out_estimated=1,
			cache_read=500,
			cache_write=100,
			cache_reported=1,
			recorded_provider="anthropic",
			service_tier="default",
			cache_ttl="5m",
			pricing_recorded=1,
			long_context_applied=0,
		)
		self.db = Mock()
		self.db.get_value.return_value = self.turn
		self.enterContext(patch.object(frappe, "db", self.db, create=True))
		self.enterContext(patch.object(usage.txn, "replay_is_safe", return_value=False))
		self.enterContext(patch.object(usage, "_tu_has_column", return_value=True))
		self.enterContext(patch.object(frappe.utils, "now_datetime", return_value=datetime(2026, 12, 20)))
		self.rates = self.enterContext(patch.object(pricing, "resolve_model_pricing"))
		self.rates.return_value = pricing.ModelRates(
			provider="anthropic", model_id="fixture", input_per_1m=None, output_per_1m=None
		)

	def reconcile(self, **fields):
		return usage.reconcile_estimated_turn_usage(
			"run",
			{
				"lastRunId": "run",
				"key": "session",
				"inputTokens": 100,
				"outputTokens": 600,
				"totalTokensFresh": True,
				**fields,
			},
		)

	def test_one_cache_component_never_zeros_its_sibling(self):
		for supplied, value, expected, omitted in [
			("cacheRead", 700, "cache_read", "cache_write"),
			("cacheWrite", 0, "cache_write", "cache_read"),
		]:
			with self.subTest(field=supplied):
				self.assertEqual(self.reconcile(**{supplied: value}), usage.USAGE_RECORDED)
				update = self.db.set_value.call_args.args[2]
				self.assertEqual(update[expected], value)
				self.assertNotIn(omitted, update)
				self.assertEqual(self.rates.call_args.kwargs["input_tokens"], 900 if value else 600)

	def test_changed_billing_dimensions_retire_snapshot_without_rewriting_history(self):
		for fields in ({"serviceTier": "batch"}, {"cacheTtl": "1h"}):
			with self.subTest(fields=fields):
				self.reconcile(**fields)
				update = self.db.set_value.call_args.args[2]
				self.assertEqual(update["pricing_recorded"], 0)
				self.assertNotIn("price_source", update)
				self.assertNotIn("input_price_per_1m", update)
		self.reconcile()
		self.assertNotIn("pricing_recorded", self.db.set_value.call_args.args[2])
		self.rates.assert_not_called()

	def test_context_threshold_change_retires_estimated_snapshot(self):
		self.rates.return_value = pricing.ModelRates(
			provider="anthropic",
			model_id="fixture",
			input_per_1m=None,
			output_per_1m=None,
			has_long_context_tier=True,
			long_context_threshold=750,
		)
		self.reconcile(inputTokens=200)
		self.assertEqual(self.db.set_value.call_args.args[2]["pricing_recorded"], 0)

	def test_late_counter_failure_rolls_back_only_this_attempt(self):
		self.db.sql.side_effect = [None, None, ValueError("session write failed")]
		with self.assertRaisesRegex(ValueError, "session write failed"):
			self.reconcile()
		point = self.db.savepoint.call_args.args[0]
		self.db.set_value.assert_called_once()
		self.db.rollback.assert_called_once_with(save_point=point)
		self.db.release_savepoint.assert_called_once_with(point)
		self.db.commit.assert_not_called()

	def test_deadlock_propagates_without_using_destroyed_savepoint(self):
		self.db.sql.side_effect = frappe.QueryDeadlockError("aborted")
		with self.assertRaises(frappe.QueryDeadlockError):
			self.reconcile()
		self.db.rollback.assert_not_called()
		self.db.release_savepoint.assert_not_called()
		self.db.commit.assert_not_called()


class TestCorrectedDashboardPrice(TestCase):
	def test_invalidated_snapshot_uses_corrected_tier_as_partial_current_estimate(self):
		from jarvis.chat import usage_dashboard as dashboard

		group = frappe._dict(
			day="2026-12-20",
			first_at=datetime(2026, 12, 20),
			last_at=datetime(2026, 12, 20),
			model="fixture",
			recorded_provider="anthropic",
			recorded_auth_mode="api_key",
			profile_agent_id="full",
			turns=1,
			tokens_in=1_000_000,
			tokens_out=0,
			pricing_recorded=0,
			price_source="catalog",
			input_price_per_1m=99,
			service_tier="batch",
		)
		catalog = [
			{
				"provider_id": "anthropic",
				"models": [
					{
						"model_id": "fixture",
						"tier": "batch",
						"input_price_per_1m_usd": 2,
						"output_price_per_1m_usd": 8,
					}
				],
			}
		]
		with (
			patch.object(frappe.utils, "today", return_value=group.day),
			patch.object(dashboard, "has_jarvis_admin_access", return_value=False),
			patch.object(dashboard, "_turn_groups", return_value=[group]),
			patch.object(dashboard, "_messages_by_day", return_value=({}, {})),
			patch.object(dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=catalog),
		):
			result = dashboard.build_usage_dashboard(user="test", period="7d")
		self.assertEqual(result["totals"]["estimatedCostUsd"], 2)
		self.assertEqual(result["totals"]["costStatus"], "partial")
		self.assertTrue(result["pricing"]["hasCurrentRateEstimates"])
		self.assertFalse(result["pricing"]["hasHistoricalRates"])
