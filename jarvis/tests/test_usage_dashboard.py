"""Tests for the Settings -> Usage dashboard read model (jarvis.chat.usage_dashboard).

Fixture Turn Usage rows carry a ``usagedash-`` session key and are deleted in
setUp and tearDown. Pricing and the model catalog are patched so cost figures
are fixed and no admin call is made.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

from jarvis.chat import usage_dashboard
from jarvis.chat.api import get_usage_dashboard

TURN_USAGE = "Jarvis Turn Usage"
USER_A = "jarvis-usagedash-a@example.test"
USER_B = "jarvis-usagedash-b@example.test"
KEY_PREFIX = "agent:usagedash-"


def _ensure_user(email: str) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Jarvis",
				"last_name": "UsageDashTest",
				"enabled": 1,
				"send_welcome_email": 0,
				"user_type": "System User",
			}
		).insert(ignore_permissions=True)


def _cleanup() -> None:
	for name in frappe.get_all(TURN_USAGE, filters={"session_key": ["like", f"{KEY_PREFIX}%"]}, pluck="name"):
		frappe.delete_doc(TURN_USAGE, name, ignore_permissions=True, force=True)


def _turn(user: str, *, day: str | None = None, **kw) -> None:
	doc = {
		"doctype": TURN_USAGE,
		"user": user,
		"session_key": f"{KEY_PREFIX}{frappe.generate_hash(length=8)}",
		"day": day or today(),
		"model": "claude-sonnet-4",
		"profile_agent_id": "",
		"tokens_in": 0,
		"tokens_out": 0,
		"cache_read": 0,
		"cache_write": 0,
		"cache_reported": 0,
		"tokens_out_estimated": 0,
	}
	doc.update(kw)
	frappe.get_doc(doc).insert(ignore_permissions=True)


class TestUsageDashboard(FrappeTestCase):
	def setUp(self):
		self._orig_user = frappe.session.user
		frappe.set_user("Administrator")
		for email in (USER_A, USER_B):
			_ensure_user(email)
		_cleanup()
		patches = (
			patch(
				"jarvis.admin_client.get_model_catalog",
				return_value=[
					{
						"provider_id": "anthropic",
						"models": [
							{
								"model_id": "claude-sonnet-4",
								"input_price_per_1m_usd": 3,
								"output_price_per_1m_usd": 15,
								"cache_read_price_per_1m_usd": 0.3,
							}
						],
					}
				],
			),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch.object(usage_dashboard, "_fallback_model_usage_rows", return_value=[]),
		)
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		_cleanup()
		frappe.set_user(self._orig_user)

	def _build(self, user: str = USER_A, **kw) -> dict:
		with patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=kw.pop("admin", False)):
			return usage_dashboard.build_usage_dashboard(user=user, **kw)

	def test_totals_add_up_turns_in_sql_groups(self):
		if not frappe.db.has_column(TURN_USAGE, "recorded_auth_mode"):
			self.skipTest("Turn Usage schema has no recorded_auth_mode column")
		_turn(
			USER_A,
			recorded_auth_mode="api_key",
			tokens_in=1_000_000,
			tokens_out=100_000,
			cache_read=2_000_000,
			cache_reported=1,
		)
		_turn(
			USER_A,
			recorded_auth_mode="api_key",
			tokens_in=1_000_000,
			tokens_out=100_000,
			tokens_out_estimated=1,
		)
		# A cache figure on a turn that did not report cache use is ignored.
		_turn(
			USER_A,
			recorded_auth_mode="api_key",
			tokens_in=0,
			tokens_out=0,
			cache_read=9_999_999,
			cache_reported=0,
		)
		_turn(USER_B, recorded_auth_mode="api_key", tokens_in=5_000_000, tokens_out=0)

		totals = self._build()["totals"]

		self.assertEqual(totals["turns"], 3)
		self.assertEqual(totals["uncachedInput"], 2_000_000)
		self.assertEqual(totals["output"], 200_000)
		self.assertEqual(totals["cachedInput"], 2_000_000)
		self.assertEqual(totals["missingUsageTurns"], 1)
		self.assertEqual(totals["estimatedOutputTurns"], 1)
		# 2M in at $3 + 0.2M out at $15 + 2M cache reads at a tenth of input.
		self.assertAlmostEqual(totals["estimatedCostUsd"], 6.0 + 3.0 + 0.6, places=6)

	def test_cost_is_null_for_unpriced_models(self):
		if not frappe.db.has_column(TURN_USAGE, "recorded_auth_mode"):
			self.skipTest("Turn Usage schema has no recorded_auth_mode column")
		_turn(USER_A, model="mystery-model", recorded_auth_mode="api_key", tokens_in=100, tokens_out=10)
		result = self._build()
		self.assertIsNone(result["totals"]["estimatedCostUsd"])
		self.assertEqual(result["totals"]["unpricedRecords"], 1)

	def test_reported_cost_coverage_requires_a_recorded_amount(self):
		if not all(
			frappe.db.has_column(TURN_USAGE, column)
			for column in ("provider_cost_reported", "provider_cost_usd")
		):
			self.skipTest("Turn Usage schema has no provider cost columns")
		_turn(USER_A, model="reported-zero", provider_cost_reported=1, provider_cost_usd=0)
		_turn(USER_A, model="reported", provider_cost_reported=1, provider_cost_usd=0.25)
		_turn(USER_A, model="unreported", provider_cost_reported=0, provider_cost_usd=1)

		col_info = frappe.db.sql(
			"""
			SELECT IS_NULLABLE
			FROM information_schema.columns
			WHERE table_schema = DATABASE()
			  AND table_name = %s
			  AND column_name = 'provider_cost_usd'
			""",
			(f"tab{TURN_USAGE}",),
		)
		can_be_null = bool(col_info and col_info[0][0] == "YES")
		if can_be_null:
			_turn(USER_A, model="missing", provider_cost_reported=1)
			frappe.db.set_value(
				TURN_USAGE,
				{"user": USER_A, "model": "missing", "session_key": ["like", f"{KEY_PREFIX}%"]},
				{"provider_cost_usd": None},
				update_modified=False,
			)

		result = self._build()
		totals = result["totals"]
		self.assertEqual(totals["providerCostRecords"], 2)
		self.assertEqual(totals["providerReportedCostUsd"], 0.25)
		models = {row["model"]: row for row in result["models"]}
		self.assertEqual(models["reported-zero"]["providerReportedCostUsd"], 0)
		if can_be_null:
			self.assertIsNone(models["missing"]["providerReportedCostUsd"])
		self.assertIsNone(models["unreported"]["providerReportedCostUsd"])

	def test_daily_rows_cover_the_whole_window(self):
		_turn(USER_A, day=add_days(today(), -2), tokens_in=10)
		daily = self._build(period="7d")["daily"]
		self.assertEqual(len(daily), 7)
		self.assertEqual(daily[-1]["date"], today())
		self.assertEqual(sum(d["uncachedInput"] for d in daily), 10)

	def test_turns_outside_the_window_are_left_out(self):
		_turn(USER_A, day=add_days(today(), -40), tokens_in=500)
		_turn(USER_A, tokens_in=7)
		self.assertEqual(self._build(period="30d")["totals"]["uncachedInput"], 7)

	def test_unknown_or_removed_period_falls_back_to_30_days(self):
		for period in ("1y", "forever", ""):
			result = self._build(period=period)
			self.assertEqual(result["period"], "30d")
			self.assertEqual(len(result["daily"]), 30)

	def test_member_asking_for_workspace_gets_only_their_own_usage(self):
		_turn(USER_A, tokens_in=1)
		_turn(USER_B, tokens_in=1000)
		result = self._build(scope="workspace", admin=False)
		self.assertEqual(result["scope"], "me")
		self.assertFalse(result["canWorkspaceScope"])
		self.assertEqual(result["totals"]["uncachedInput"], 1)

	def test_admin_workspace_scope_includes_every_user(self):
		_turn(USER_A, tokens_in=1)
		_turn(USER_B, tokens_in=1000)
		result = self._build(scope="workspace", admin=True)
		self.assertEqual(result["scope"], "workspace")
		self.assertGreaterEqual(result["totals"]["uncachedInput"], 1001)

	def test_agent_filter_narrows_rows_and_main_means_the_default_agent(self):
		_turn(USER_A, tokens_in=1)
		_turn(USER_A, profile_agent_id="role-hr", tokens_in=20)

		hr = self._build(agent_id="role-hr")
		self.assertEqual(hr["totals"]["uncachedInput"], 20)
		self.assertEqual(hr["agentId"], "role-hr")

		main = self._build(agent_id="main")
		self.assertEqual(main["totals"]["uncachedInput"], 1)
		self.assertEqual(main["agentId"], "full")

		self.assertEqual({a["id"] for a in main["availableAgents"]}, {"full", "role-hr"})

	def test_nullable_legacy_agent_fields_are_included_in_interactive_filters(self):
		_turn(USER_A, tokens_in=5)
		_turn(USER_A, tokens_in=7, profile_agent_id="role-hr")
		_turn(USER_A, tokens_in=11, profile_agent_id="aux:title")
		# Simulate historical rows even when ORM defaults populate new fields.
		for agent in ("", "role-hr", "aux:title"):
			fields = {"profile_tier": None, "profile_agent_id": agent or None}
			if frappe.db.has_column(TURN_USAGE, "usage_kind"):
				fields["usage_kind"] = None
			frappe.db.set_value(
				TURN_USAGE,
				{"user": USER_A, "session_key": ["like", f"{KEY_PREFIX}%"], "profile_agent_id": agent},
				fields,
				update_modified=False,
			)
		for agent, expected in (("full", 5), ("role-hr", 7), ("background", 11)):
			with self.subTest(agent=agent):
				self.assertEqual(self._build(agent_id=agent)["totals"]["uncachedInput"], expected)

	def test_agent_id_not_in_the_users_agents_is_never_echoed(self):
		_turn(USER_A, tokens_in=1)
		for raw in ("role-finance", "<img src=x>", "' OR 1=1 --"):
			result = self._build(agent_id=raw)
			self.assertIsNone(result["agentId"], raw)
			self.assertEqual(result["totals"]["turns"], 0)

	def test_endpoint_reads_the_session_user_only(self):
		_turn(USER_A, tokens_in=3)
		_turn(USER_B, tokens_in=4000)
		frappe.set_user(USER_A)
		with patch("jarvis.chat.api.require_jarvis_access"):
			result_invalid_agent = get_usage_dashboard(scope="workspace", agent_id="nope")
			result = get_usage_dashboard(scope="workspace")
		self.assertEqual(result_invalid_agent["scope"], "me")
		self.assertIsNone(result_invalid_agent["agentId"])
		self.assertTrue(result_invalid_agent["agentUnavailable"])
		self.assertEqual(result_invalid_agent["totals"]["uncachedInput"], 0)
		self.assertEqual(result["scope"], "me")
		self.assertIsNone(result["agentId"])
		self.assertEqual(result["totals"]["uncachedInput"], 3)

	def test_empty_window_never_injects_legacy_monthly_counters_into_daily_totals(self):
		# User consumed 500k tokens earlier in the month (monthly counter), 0 turns in last 7 days.
		with patch.object(
			usage_dashboard,
			"_legacy_monthly_summary",
			return_value={
				"month": "2026-12",
				"scope": "me",
				"inputTokens": 450_000,
				"outputTokens": 50_000,
				"totalTokens": 500_000,
				"models": [
					{
						"model": "claude-sonnet-4",
						"inputTokens": 450_000,
						"outputTokens": 50_000,
						"totalTokens": 500_000,
					}
				],
				"note": "Monthly counters only",
			},
		):
			result = self._build(period="7d")

		self.assertEqual(result["totals"]["turns"], 0)
		self.assertEqual(result["totals"]["processedTokens"], 0)
		self.assertIsNone(result["totals"]["estimatedCostUsd"])
		self.assertEqual(result["daily"][-1]["processedTokens"], 0)
		self.assertEqual(len(result["daily"]), 7)
		self.assertEqual(result["instrumentationState"], "legacy_only")
		self.assertEqual(result["legacyMonthly"]["totalTokens"], 500_000)
		self.assertEqual(result["models"], [])

	def test_turns_outside_7d_window_show_empty_in_window_state(self):
		_turn(USER_A, day=add_days(today(), -20), tokens_in=500_000, tokens_out=10_000)
		result = self._build(period="7d")
		self.assertEqual(result["totals"]["turns"], 0)
		self.assertEqual(result["totals"]["processedTokens"], 0)
		self.assertEqual(result["instrumentationState"], "empty_in_window")
		self.assertEqual(len(result["daily"]), 7)
		self.assertTrue(all(d["processedTokens"] == 0 for d in result["daily"]))

	def test_90d_period_and_leap_year_boundary(self):
		with patch("frappe.utils.today", return_value="2024-03-01"):
			_turn(USER_A, day="2024-02-29", tokens_in=123, tokens_out=45)
			result = self._build(period="90d")
		self.assertEqual(result["period"], "90d")
		self.assertEqual(len(result["daily"]), 90)
		self.assertEqual(result["totals"]["uncachedInput"], 123)
		self.assertEqual(result["totals"]["output"], 45)
		leap_day = next(d for d in result["daily"] if d["date"] == "2024-02-29")
		self.assertEqual(leap_day["uncachedInput"], 123)

	def test_agent_filter_marks_unattributable_messages_and_skills_unavailable(self):
		_turn(USER_A, tokens_in=100, tokens_out=20)
		_turn(USER_A, profile_agent_id="role-hr", tokens_in=500, tokens_out=50)
		with (
			patch.object(usage_dashboard, "_messages_by_day", return_value=({today(): 12}, {})) as msg_q,
			patch.object(
				usage_dashboard,
				"_skill_breakdown",
				return_value=(
					[{"skillId": "sk1", "skillName": "Skill 1", "loads": 3, "users": 1, "share": 1.0}],
					{"totalToolCalls": 3, "totalSkills": 1, "truncated": False},
				),
			) as skill_q,
		):
			filtered = self._build(agent_id="role-hr")
			msg_q.assert_not_called()
			skill_q.assert_not_called()

		self.assertIsNone(filtered["totals"]["userMessages"])
		self.assertTrue(all(d["userMessages"] is None for d in filtered["daily"]))
		self.assertNotIn("skills", filtered)
		self.assertEqual(filtered["metricScopes"]["userMessages"], "unavailable_for_agent_filter")
		self.assertEqual(filtered["metricScopes"]["skills"], "unavailable_for_agent_filter")

	def test_unavailable_agent_never_exposes_other_users_or_unfiltered_messages(self):
		_turn(USER_A, tokens_in=10)
		_turn(USER_B, profile_agent_id="role-secret", tokens_in=999)
		with patch.object(usage_dashboard, "_messages_by_day", return_value=({today(): 5}, {})):
			result = self._build(user=USER_A, agent_id="role-secret")
		self.assertIsNone(result["agentId"])
		self.assertTrue(result["agentUnavailable"])
		self.assertEqual(result["totals"]["turns"], 0)
		self.assertIsNone(result["totals"]["userMessages"])
		self.assertEqual({a["id"] for a in result["availableAgents"]}, {"full"})

	def test_multi_provider_and_unknown_models_keep_usage_and_distinguish_free_vs_unpriced(self):
		if not frappe.db.has_column(TURN_USAGE, "recorded_auth_mode"):
			self.skipTest("Turn Usage schema has no recorded_auth_mode column")
		_turn(
			USER_A,
			model="claude-sonnet-4",
			recorded_auth_mode="api_key",
			tokens_in=1_000_000,
			tokens_out=0,
		)  # priced: $3.00
		_turn(
			USER_A,
			model="openrouter/llama-3.3:free",
			recorded_auth_mode="api_key",
			tokens_in=50_000,
			tokens_out=10_000,
		)  # explicit free: $0.00
		_turn(
			USER_A,
			model="custom-unpriced-7b",
			recorded_auth_mode="api_key",
			tokens_in=400_000,
			tokens_out=100_000,
		)  # unpriced: None

		result = self._build()
		# Total tokens include all models regardless of pricing: 1M + 60k + 500k = 1.56M
		self.assertEqual(result["totals"]["processedTokens"], 1_560_000)
		# Partial estimate preserves known $3.00 subtotal and flags unpricedRecords=1
		self.assertAlmostEqual(result["totals"]["estimatedCostUsd"], 3.0, places=6)
		self.assertEqual(result["totals"]["costStatus"], "partial")
		self.assertEqual(result["totals"]["unpricedRecords"], 1)
		self.assertEqual(result["totals"]["pricedRecords"], 2)

		by_model = {m["model"]: m for m in result["models"]}
		self.assertEqual(by_model["openrouter/llama-3.3:free"]["estimatedCostUsd"], 0.0)
		self.assertEqual(by_model["openrouter/llama-3.3:free"]["costStatus"], "complete")
		self.assertIsNone(by_model["custom-unpriced-7b"]["estimatedCostUsd"])
		self.assertEqual(by_model["custom-unpriced-7b"]["costStatus"], "unavailable")

		# Shares must NOT mix cost and tokens when partial pricing exists (sum <= 1.0)
		total_share = sum(m["share"] for m in result["models"])
		self.assertAlmostEqual(total_share, 1.0, places=6)
		self.assertTrue(all(0.0 <= m["share"] <= 1.0 for m in result["models"]))

	def test_local_ollama_model_without_pricing_is_unpriced(self):
		if not frappe.db.has_column(TURN_USAGE, "recorded_auth_mode"):
			self.skipTest("Turn Usage schema has no recorded_auth_mode column")
		_turn(
			USER_A, model="llama3.3:latest", recorded_auth_mode="api_key", tokens_in=10_000, tokens_out=2_000
		)
		with patch.object(
			usage_dashboard,
			"_catalog_and_settings_context",
			return_value=({}, {"llama3.3:latest": "ollama"}, {}),
		):
			result = self._build()
		self.assertIsNone(result["totals"]["estimatedCostUsd"])
		self.assertEqual(result["totals"]["costStatus"], "unavailable")
		self.assertEqual(result["totals"]["unpricedRecords"], 1)
		self.assertEqual(result["models"][0]["provider"], "ollama")
		self.assertIsNone(result["models"][0]["estimatedCostUsd"])

	def test_explicitly_free_model_is_zero_cost(self):
		if not frappe.db.has_column(TURN_USAGE, "recorded_auth_mode"):
			self.skipTest("Turn Usage schema has no recorded_auth_mode column")
		_turn(
			USER_A,
			model="meta-llama/llama-3.3-70b-instruct:free",
			recorded_auth_mode="api_key",
			tokens_in=10_000,
			tokens_out=2_000,
		)
		with patch.object(
			usage_dashboard,
			"_catalog_and_settings_context",
			return_value=({"meta-llama/llama-3.3-70b-instruct:free": "openrouter"}, {}, {}),
		):
			result = self._build()
		self.assertEqual(result["totals"]["estimatedCostUsd"], 0.0)
		self.assertEqual(result["totals"]["costStatus"], "complete")
		self.assertEqual(result["totals"]["unpricedRecords"], 0)
		self.assertEqual(result["totals"]["pricedRecords"], 1)

	def test_same_model_through_different_providers_stays_separate(self):
		# Verify _infer_provider gives precedence to recorded_provider over settings and catalog.
		p_direct = usage_dashboard._infer_provider(
			"claude-sonnet-4",
			{"claude-sonnet-4": "anthropic"},
			{"claude-sonnet-4": "openrouter"},
			recorded_provider="anthropic",
		)
		p_routed = usage_dashboard._infer_provider(
			"claude-sonnet-4",
			{"claude-sonnet-4": "anthropic"},
			{"claude-sonnet-4": "anthropic"},
			recorded_provider="openrouter",
		)
		p_settings = usage_dashboard._infer_provider(
			"claude-sonnet-4",
			{"claude-sonnet-4": "anthropic"},
			{"claude-sonnet-4": "google_vertex"},
			recorded_provider="",
		)
		self.assertEqual(p_direct, "anthropic")
		self.assertEqual(p_routed, "openrouter")
		self.assertEqual(p_settings, "google_vertex")

	def test_skill_breakdown_preserves_distinct_ids_users_and_population_share(self):
		# Simulate 51 total skills (total_calls=100) where top 2 share the same title.
		class _FakeQB:
			def __init__(self, rows):
				self._rows = rows

			def join(self, *a, **kw):
				return self

			def on(self, *a, **kw):
				return self

			def select(self, *a, **kw):
				return self

			def where(self, *a, **kw):
				return self

			def groupby(self, *a, **kw):
				return self

			def orderby(self, *a, **kw):
				return self

			def limit(self, *a, **kw):
				return self

			def run(self, as_dict=True):
				return self._rows

		pop_rows = [frappe._dict({"total_calls": 100, "distinct_skills": 51})]
		top_rows = [
			frappe._dict({"skill": "skill-doc-1", "loads": 10, "users": 2}),
			frappe._dict({"skill": "skill-doc-2", "loads": 5, "users": 1}),
		]
		qb_calls = iter([_FakeQB(pop_rows), _FakeQB(top_rows)])
		skill_docs = [
			frappe._dict({"name": "skill-doc-1", "title": "Invoice Entry", "skill_name": "inv-1"}),
			frappe._dict({"name": "skill-doc-2", "title": "Invoice Entry", "skill_name": "inv-2"}),
		]
		with (
			patch.object(usage_dashboard.frappe.db, "has_column", return_value=True),
			patch.object(usage_dashboard.frappe.qb, "from_", side_effect=lambda *a, **kw: next(qb_calls)),
			patch.object(usage_dashboard.frappe, "get_all", return_value=skill_docs),
		):
			items, meta = usage_dashboard._skill_breakdown(
				user=USER_A, is_workspace=True, start_dt="2026-12-01 00:00:00", end_dt="2026-12-21 00:00:00"
			)

		self.assertEqual(len(items), 2)
		self.assertEqual(items[0]["skillId"], "skill-doc-1")
		self.assertEqual(items[1]["skillId"], "skill-doc-2")
		self.assertEqual(items[0]["skillName"], "Invoice Entry")
		self.assertEqual(items[1]["skillName"], "Invoice Entry")
		self.assertEqual(items[0]["users"], 2)
		self.assertNotIn("agents", items[0])
		self.assertAlmostEqual(items[0]["share"], 0.10, places=6)  # 10 / 100, NOT 10 / 15
		self.assertIsNone(items[0]["tokens"])
		self.assertIsNone(items[0]["estimatedCostUsd"])
		self.assertTrue(meta["truncated"])
		self.assertEqual(meta["totalSkills"], 51)
		self.assertEqual(meta["totalToolCalls"], 100)


class TestUsageDashboardAuthModeRegression(FrappeTestCase):
	"""Regression coverage for credential-based cost separation (API-only, subscription-only,
	mixed usage, missing pricing, and immutable execution credential attribution)."""

	def setUp(self):
		self._orig_user = frappe.session.user
		frappe.set_user("Administrator")
		_ensure_user(USER_A)
		self.catalog = [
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
						"model_id": "gpt-5.6-sol",
						"tier": "subscription",
						"input_price_per_1m_usd": 0,
						"output_price_per_1m_usd": 0,
					},
				],
			},
			{
				"provider_id": "openrouter",
				"models": [
					{
						"model_id": "openai/gpt-5.6-sol",
						"tier": "api_key",
						"input_price_per_1m_usd": 2.0,
						"output_price_per_1m_usd": 10.0,
					}
				],
			},
		]

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.set_user(self._orig_user)

	def _build_with_groups(self, rows: list[frappe._dict], *, settings_providers=None) -> dict:
		d0 = today()
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=rows),
			patch.object(
				usage_dashboard, "_available_agents", return_value=[{"id": "full", "label": "Main"}]
			),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({d0: len(rows)}, {})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_collection_bounds", return_value=(None, None)),
			patch.object(
				usage_dashboard,
				"_catalog_and_settings_context",
				return_value=({}, settings_providers or {}, {}),
			),
			patch("jarvis.admin_client.get_model_catalog", return_value=self.catalog),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			return usage_dashboard.build_usage_dashboard(user=USER_A, period="7d")

	def test_api_only_reported_vs_estimated_never_combined(self):
		d0 = today()
		rows = [
			# API-key turn with trusted provider-reported cost ($0.42)
			frappe._dict(
				day=d0,
				model="anthropic/claude-sonnet-4-6",
				profile_agent_id="",
				recorded_provider="openrouter",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=100_000,
				tokens_out=20_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				provider_cost_count=1,
				provider_cost_usd=0.42,
			),
			# API-key turn without provider-reported cost -> estimated ($3/1M * 1M + $15/1M * 100k = $4.50)
			frappe._dict(
				day=d0,
				model="claude-sonnet-4-6",
				profile_agent_id="",
				recorded_provider="anthropic",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=1_000_000,
				tokens_out=100_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				provider_cost_count=0,
				provider_cost_usd=None,
			),
		]
		dash = self._build_with_groups(rows)
		totals = dash["totals"]
		self.assertAlmostEqual(totals["providerReportedCostUsd"], 0.42, places=6)
		self.assertEqual(totals["providerCostRecords"], 1)
		self.assertAlmostEqual(totals["estimatedCostUsd"], 4.5, places=6)
		self.assertEqual(totals["apiKeyTurns"], 2)
		self.assertEqual(totals["apiEstimatedTurns"], 1)
		self.assertEqual(totals["costStatus"], "complete")
		self.assertEqual(totals["processedTokens"], 1_220_000)

	def test_api_only_all_reported_cost_hides_estimated_cost(self):
		d0 = today()
		rows = [
			frappe._dict(
				day=d0,
				model="openai/gpt-5.6-sol",
				profile_agent_id="",
				recorded_provider="openrouter",
				recorded_auth_mode="api_key",
				turns=2,
				tokens_in=500_000,
				tokens_out=50_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				provider_cost_count=2,
				provider_cost_usd=1.25,
			)
		]
		dash = self._build_with_groups(rows)
		totals = dash["totals"]
		self.assertAlmostEqual(totals["providerReportedCostUsd"], 1.25, places=6)
		self.assertIsNone(totals["estimatedCostUsd"])
		self.assertEqual(totals["apiEstimatedTurns"], 0)
		self.assertEqual(totals["costStatus"], "none")

	def test_subscription_only_never_shows_estimated_api_cost(self):
		d0 = today()
		rows = [
			frappe._dict(
				day=d0,
				model="claude-sonnet-4-6",
				profile_agent_id="",
				recorded_provider="anthropic",
				recorded_auth_mode="subscription",
				turns=3,
				tokens_in=500_000,
				tokens_out=100_000,
				cache_read=200_000,
				cache_write=0,
				cache_reported=1,
			),
			frappe._dict(
				day=d0,
				model="gpt-4o",
				profile_agent_id="",
				recorded_provider="openai",
				recorded_auth_mode="subscription",
				turns=2,
				tokens_in=200_000,
				tokens_out=50_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
			),
		]
		# Even if current settings point those models to api_key, historical subscription
		# attribution must never emit estimated API costs.
		dash = self._build_with_groups(
			rows, settings_providers={"claude-sonnet-4-6": "anthropic", "gpt-4o": "openai"}
		)
		totals = dash["totals"]
		self.assertIsNone(totals["estimatedCostUsd"])
		self.assertIsNone(totals["providerReportedCostUsd"])
		self.assertEqual(totals["costStatus"], "none")
		self.assertEqual(totals["subscriptionTurns"], 5)
		self.assertEqual(totals["apiKeyTurns"], 0)
		self.assertEqual(totals["apiEstimatedTurns"], 0)
		self.assertEqual(totals["unpricedRecords"], 0)
		self.assertEqual(totals["displayedTokens"], 850_000)
		self.assertEqual(totals["processedTokens"], 1_050_000)

	def test_mixed_subscription_and_api_prices_only_api_and_keeps_combined_tokens(self):
		d0 = today()
		rows = [
			# Same model on Claude Pro subscription -> $0 estimated / excluded from cost
			frappe._dict(
				day=d0,
				model="claude-sonnet-4-6",
				profile_agent_id="",
				recorded_provider="anthropic",
				recorded_auth_mode="subscription",
				turns=4,
				tokens_in=1_000_000,
				tokens_out=200_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
			),
			# Same model on Anthropic API key -> $3.00 + $1.50 = $4.50
			frappe._dict(
				day=d0,
				model="claude-sonnet-4-6",
				profile_agent_id="",
				recorded_provider="anthropic",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=1_000_000,
				tokens_out=100_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
			),
			# ChatGPT Pro subscription -> excluded from cost
			frappe._dict(
				day=d0,
				model="gpt-4o",
				profile_agent_id="role-hr",
				recorded_provider="openai",
				recorded_auth_mode="subscription",
				turns=2,
				tokens_in=400_000,
				tokens_out=100_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
			),
		]
		dash = self._build_with_groups(rows)
		totals = dash["totals"]
		self.assertEqual(totals["turns"], 7)
		self.assertEqual(totals["processedTokens"], 2_800_000)
		self.assertEqual(totals["subscriptionTurns"], 6)
		self.assertEqual(totals["apiKeyTurns"], 1)
		self.assertEqual(totals["apiEstimatedTurns"], 1)
		self.assertAlmostEqual(totals["estimatedCostUsd"], 4.5, places=6)
		self.assertEqual(totals["costStatus"], "complete")
		self.assertTrue(dash["pricing"]["hasMixedAuthModes"])

		agents = {a["agentId"]: a for a in dash["agents"]}
		self.assertEqual(agents["role-hr"]["processedTokens"], 500_000)
		self.assertIsNone(agents["role-hr"]["estimatedCostUsd"])
		self.assertEqual(agents["role-hr"]["costStatus"], "none")
		self.assertAlmostEqual(agents["full"]["estimatedCostUsd"], 4.5, places=6)

	def test_missing_pricing_on_api_key_model_is_unavailable_not_zero(self):
		d0 = today()
		rows = [
			frappe._dict(
				day=d0,
				model="unknown-vendor-model-x",
				profile_agent_id="",
				recorded_provider="openai_compat",
				recorded_auth_mode="api_key",
				turns=2,
				tokens_in=150_000,
				tokens_out=30_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
			)
		]
		dash = self._build_with_groups(rows)
		totals = dash["totals"]
		self.assertIsNone(totals["estimatedCostUsd"])
		self.assertEqual(totals["costStatus"], "unavailable")
		self.assertEqual(totals["apiEstimatedTurns"], 2)
		self.assertEqual(totals["unpricedRecords"], 2)
		self.assertEqual(totals["pricedRecords"], 0)
		self.assertIsNone(dash["models"][0]["estimatedCostUsd"])
		self.assertEqual(dash["models"][0]["costStatus"], "unavailable")

	def test_unattributed_legacy_dual_mode_row_does_not_guess_from_model_or_settings(self):
		d0 = today()
		rows = [
			frappe._dict(
				day=d0,
				model="gpt-4o",
				profile_agent_id="",
				recorded_provider="openai",
				recorded_auth_mode="",
				turns=1,
				tokens_in=100_000,
				tokens_out=20_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
			)
		]
		dash = self._build_with_groups(rows, settings_providers={"gpt-4o": "openai"})
		self.assertIsNone(dash["totals"]["estimatedCostUsd"])
		self.assertEqual(dash["totals"]["costStatus"], "none")
		self.assertEqual(dash["totals"]["apiEstimatedTurns"], 0)

	def test_execution_credential_resolution_handles_runtime_markers_and_mixed_pool(self):
		from jarvis.chat import usage

		# 1. claude-cli runtime marker -> subscription even when API-key row exists for same model
		mixed_settings = frappe._dict(
			models=[
				frappe._dict(
					enabled=1,
					model="claude-sonnet-4-6",
					provider="anthropic",
					credential_type="api_key",
					order=0,
				),
				frappe._dict(
					enabled=1,
					model="claude-sonnet-4-6",
					credential_type="subscription",
					order=1,
					accounts=[{"upstream": "anthropic", "account_ref": "sub-1"}],
				),
			]
		)
		with patch("jarvis.chat.usage.frappe.get_cached_doc", return_value=mixed_settings):
			prov_sub, auth_sub = usage._resolve_execution_identity(
				{
					"model": "claude-sonnet-4-6",
					"modelProvider": "anthropic",
					"agentRuntime": {"id": "claude-cli"},
				},
				model="claude-sonnet-4-6",
				raw_provider="anthropic",
			)
			prov_api_numbered, auth_api_numbered = usage._resolve_execution_identity(
				{"model": "claude-sonnet-4-6", "modelProvider": "anthropic-0"},
				model="claude-sonnet-4-6",
				raw_provider="anthropic-0",
			)
			prov_api_plain, auth_api_plain = usage._resolve_execution_identity(
				{"model": "claude-sonnet-4-6", "modelProvider": "anthropic"},
				model="claude-sonnet-4-6",
				raw_provider="anthropic",
			)
		self.assertEqual((prov_sub, auth_sub), ("anthropic", "subscription"))
		self.assertEqual((prov_api_numbered, auth_api_numbered), ("anthropic", "api_key"))
		self.assertEqual((prov_api_plain, auth_api_plain), ("anthropic", "api_key"))

		# 2. Bifrost proxy door ("openai_compat") serving ChatGPT subscription model
		proxy_mixed = frappe._dict(
			models=[
				frappe._dict(
					enabled=1,
					model="gpt-5.6-sol",
					credential_type="subscription",
					order=0,
					accounts=[{"upstream": "openai", "account_ref": "codex-1"}],
				),
				frappe._dict(
					enabled=1,
					model="deepseek-chat",
					provider="deepseek",
					credential_type="api_key",
					order=1,
				),
			]
		)
		with patch("jarvis.chat.usage.frappe.get_cached_doc", return_value=proxy_mixed):
			prov_door, auth_door = usage._resolve_execution_identity(
				{"model": "gpt-5.6-sol", "modelProvider": "openai_compat"},
				model="gpt-5.6-sol",
				raw_provider="openai_compat",
			)
			prov_ds, auth_ds = usage._resolve_execution_identity(
				{"model": "deepseek-chat", "modelProvider": "deepseek-0"},
				model="deepseek-chat",
				raw_provider="deepseek-0",
			)
		self.assertEqual((prov_door, auth_door), ("openai", "subscription"))
		self.assertEqual((prov_ds, auth_ds), ("deepseek", "api_key"))

		# 3. Direct mode switched later does not alter historical Turn Usage row attribution
		direct_sub = frappe._dict(models=[], llm_auth_mode="oauth", llm_provider="OpenAI")
		with patch("jarvis.chat.usage.frappe.get_cached_doc", return_value=direct_sub):
			_, direct_auth = usage._resolve_execution_identity(
				{"model": "gpt-4o", "modelProvider": "openai"},
				model="gpt-4o",
				raw_provider="openai",
			)
		self.assertEqual(direct_auth, "subscription")

	def test_api_key_section_isolates_api_tokens_and_reported_costs(self):
		d0 = today()
		groups = [
			frappe._dict(
				day=d0,
				model="gpt-6.2-sol",
				profile_agent_id="",
				recorded_provider="openai-codex",
				recorded_auth_mode="subscription",
				turns=1,
				tokens_in=500_000,
				tokens_out=100_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				provider_cost_count=0,
				provider_cost_usd=None,
			),
			frappe._dict(
				day=d0,
				model="gpt-5.6-sol",
				profile_agent_id="",
				recorded_provider="openai",
				recorded_auth_mode="",
				turns=1,
				tokens_in=200_000,
				tokens_out=50_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				provider_cost_count=0,
				provider_cost_usd=None,
			),
			frappe._dict(
				day=d0,
				model="claude-haiku-4-5",
				profile_agent_id="",
				recorded_provider="anthropic-0",
				recorded_auth_mode="",
				turns=1,
				tokens_in=10_000,
				tokens_out=2_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				provider_cost_count=0,
				provider_cost_usd=None,
			),
			frappe._dict(
				day=d0,
				model="google/gemini-2.5-pro",
				profile_agent_id="",
				recorded_provider="openrouter",
				recorded_auth_mode="api_key",
				turns=1,
				tokens_in=5_000,
				tokens_out=1_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				provider_cost_count=1,
				provider_cost_usd=0.12,
			),
		]
		settings_doc = frappe._dict(
			models=[
				frappe._dict(
					enabled=1, provider="anthropic", model="claude-haiku-4-5", credential_type="api_key"
				),
				frappe._dict(
					enabled=1, provider="openrouter", model="google/gemini-2.5-pro", credential_type="api_key"
				),
			]
		)
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=groups),
			patch.object(usage_dashboard, "_available_agents", return_value=[]),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({}, {})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_collection_bounds", return_value=(None, None)),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
			patch("jarvis.chat.usage_dashboard.frappe.get_cached_doc", return_value=settings_doc),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d")

		self.assertEqual(dash["apiKeyProviders"], ["anthropic", "openrouter"])
		api_section = dash["apiKey"]
		# Strictly API-key tokens (12k + 6k = 18k); subscription (600k) and legacy unknown (250k) excluded.
		self.assertEqual(api_section["totals"]["displayedTokens"], 18_000)
		self.assertEqual(api_section["totals"]["turns"], 2)
		self.assertEqual(api_section["totals"]["providerReportedCostUsd"], 0.12)
		self.assertTrue(api_section["hasReportedCost"])
		self.assertEqual(api_section["providers"], ["anthropic", "openrouter"])
		self.assertEqual(dash["totals"]["displayedTokens"], 868_000)
