"""Tests for the Settings -> Usage dashboard read model (jarvis.chat.usage_dashboard).

Rows are real Turn Usage rows with a ``usagedash-`` session key, deleted in setUp and
tearDown, so the SQL is what is under test. The model catalog is patched: no admin call.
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
		p = patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {}))
		p.start()
		self.addCleanup(p.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		_cleanup()
		frappe.set_user(self._orig_user)

	def _build(self, user: str = USER_A, *, admin: bool = False, **kw) -> dict:
		with patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=admin):
			return usage_dashboard.build_usage_dashboard(user=user, **kw)

	def test_totals_add_up_the_users_own_turns(self):
		_turn(USER_A, tokens_in=1000, tokens_out=100, cache_read=2000, cache_write=30, cache_reported=1)
		_turn(USER_A, tokens_in=500, tokens_out=50, tokens_out_estimated=1)
		# A cache figure on a turn that did not report cache use is ignored, and a turn with
		# no tokens at all is counted as missing its usage.
		_turn(USER_A, cache_read=9_999_999)
		_turn(USER_B, tokens_in=5_000_000)

		totals = self._build()["totals"]

		self.assertEqual(totals["turns"], 3)
		self.assertEqual(totals["uncachedInput"], 1500)
		self.assertEqual(totals["output"], 150)
		self.assertEqual(totals["cachedInput"], 2000)
		self.assertEqual(totals["cacheCreation"], 30)
		self.assertEqual(totals["displayedTokens"], 1680)
		self.assertEqual(totals["processedTokens"], 3680)
		self.assertEqual(totals["missingUsageTurns"], 1)
		self.assertEqual(totals["estimatedOutputTurns"], 1)

	def test_only_reasoning_billed_on_top_of_output_is_added(self):
		_turn(USER_A, tokens_out=100, reasoning_tokens=40, reasoning_reported=1)
		_turn(
			USER_A, tokens_out=100, reasoning_tokens=15, reasoning_reported=1, additional_reasoning_tokens=15
		)
		totals = self._build()["totals"]
		self.assertEqual(totals["additionalReasoningTokens"], 15)
		self.assertEqual(totals["displayedTokens"], 215)

	def test_background_work_is_counted_whichever_way_it_was_marked(self):
		_turn(USER_A, tokens_in=1)
		_turn(USER_A, tokens_in=1, profile_agent_id="aux:title")
		_turn(USER_A, tokens_in=1, profile_tier="auxiliary")
		_turn(USER_A, tokens_in=1, usage_kind="auxiliary_user")
		# Rows from before these columns existed hold NULL, not an empty string.
		frappe.db.set_value(
			TURN_USAGE,
			{"user": USER_A, "session_key": ["like", f"{KEY_PREFIX}%"], "profile_agent_id": "aux:title"},
			{"profile_tier": None, "usage_kind": None, "attribution_scope": None},
			update_modified=False,
		)
		totals = self._build()["totals"]
		self.assertEqual((totals["turns"], totals["auxiliaryOperations"]), (4, 3))

	def test_reported_cost_counts_only_turns_with_an_amount(self):
		_turn(USER_A, model="zero", provider_cost_reported=1, provider_cost_usd=0)
		_turn(USER_A, model="paid", provider_cost_reported=1, provider_cost_usd=0.25)
		_turn(USER_A, model="unreported", provider_cost_reported=0, provider_cost_usd=1)
		result = self._build()
		self.assertEqual(result["totals"]["providerCostRecords"], 2)
		self.assertEqual(result["totals"]["providerReportedCostUsd"], 0.25)
		models = {row["model"]: row["providerReportedCostUsd"] for row in result["models"]}
		self.assertEqual(models, {"zero": 0, "paid": 0.25, "unreported": None})

	def test_sections_split_by_the_recorded_sign_in_type(self):
		_turn(USER_A, tokens_in=1, recorded_auth_mode="subscription")
		_turn(USER_A, tokens_in=2, recorded_provider="openai-codex")
		_turn(USER_A, tokens_in=10, recorded_auth_mode="api_key")
		_turn(USER_A, tokens_in=20, recorded_provider="anthropic-0")
		_turn(USER_A, tokens_in=30, provider_cost_reported=1, provider_cost_usd=0.5)
		_turn(USER_A, tokens_in=100, recorded_auth_mode="local")
		_turn(USER_A, tokens_in=1000)

		result = self._build()

		self.assertEqual(result["subscription"]["totals"]["displayedTokens"], 3)
		self.assertIsNone(result["subscription"]["totals"]["providerReportedCostUsd"])
		self.assertEqual(result["apiKey"]["totals"]["displayedTokens"], 60)
		self.assertEqual(result["apiKey"]["totals"]["providerReportedCostUsd"], 0.5)
		self.assertEqual(result["unknownAuthTokens"], 1000)
		self.assertEqual(result["totals"]["displayedTokens"], 1163)

	def test_an_old_turn_is_never_assigned_a_sign_in_type_from_its_provider_name(self):
		_turn(USER_A, tokens_in=7, model="deepseek-chat", recorded_provider="deepseek")
		result = self._build()
		self.assertEqual(result["unknownAuthTokens"], 7)
		self.assertEqual(result["apiKey"]["totals"]["turns"], 0)

	def test_every_split_adds_up_to_the_totals(self):
		_turn(USER_A, tokens_in=5, model="gpt-5.5", recorded_auth_mode="api_key")
		_turn(USER_A, tokens_in=6, model="gpt-5.5", recorded_provider="openrouter")
		_turn(USER_A, tokens_in=7, day=add_days(today(), -2))
		result = self._build(period="7d")
		for key in ("daily", "providerDaily", "models"):
			self.assertEqual(sum(row["displayedTokens"] for row in result[key]), 18, key)
		providers = {(m["provider"], m["model"]) for m in result["models"]}
		self.assertEqual(
			providers, {("openai", "gpt-5.5"), ("openrouter", "gpt-5.5"), ("anthropic", "claude-sonnet-4")}
		)

	def test_daily_rows_cover_the_whole_window_and_nothing_outside_it(self):
		_turn(USER_A, day=add_days(today(), -2), tokens_in=10)
		_turn(USER_A, day=add_days(today(), -40), tokens_in=500)
		result = self._build(period="7d")
		self.assertEqual(len(result["daily"]), 7)
		self.assertEqual(result["daily"][-1]["date"], today())
		self.assertEqual(result["totals"]["uncachedInput"], 10)
		self.assertEqual(self._build(period="90d")["totals"]["uncachedInput"], 510)

	def test_window_crosses_a_leap_day(self):
		with patch("frappe.utils.today", return_value="2024-03-01"):
			_turn(USER_A, day="2024-02-29", tokens_in=123)
			result = self._build(period="90d")
		self.assertEqual(len(result["daily"]), 90)
		leap_day = next(d for d in result["daily"] if d["date"] == "2024-02-29")
		self.assertEqual(leap_day["uncachedInput"], 123)

	def test_unknown_or_removed_period_falls_back_to_30_days(self):
		for period in ("1y", "forever", ""):
			result = self._build(period=period)
			self.assertEqual((result["period"], len(result["daily"])), ("30d", 30))

	def test_member_asking_for_workspace_gets_only_their_own_usage(self):
		_turn(USER_A, tokens_in=1)
		_turn(USER_B, tokens_in=1000)
		result = self._build(scope="workspace")
		self.assertEqual(result["scope"], "me")
		self.assertFalse(result["canWorkspaceScope"])
		for key in ("subscriptionProviders", "apiKeyProviders", "apiBalanceProviders"):
			self.assertNotIn(key, result)
		self.assertEqual(result["totals"]["uncachedInput"], 1)

	def test_workspace_scope_adds_every_user_and_the_workspaces_own_work(self):
		before = self._build(scope="workspace", admin=True)["totals"]["uncachedInput"]
		_turn(USER_A, tokens_in=1)
		_turn(USER_B, tokens_in=10)
		_turn("", tokens_in=100, usage_kind="auxiliary_workspace", attribution_scope="workspace")
		_turn("", tokens_in=1000, usage_kind="unattributed", attribution_scope="unattributed")
		result = self._build(scope="workspace", admin=True)
		self.assertEqual(result["scope"], "workspace")
		self.assertEqual(result["totals"]["uncachedInput"] - before, 111)
		for key in ("subscriptionProviders", "apiKeyProviders", "apiBalanceProviders"):
			self.assertIsInstance(result[key], list)

	def test_workspace_work_is_not_part_of_one_users_usage(self):
		_turn(USER_A, tokens_in=1)
		_turn(USER_A, tokens_in=50, usage_kind="auxiliary_workspace", attribution_scope="workspace")
		self.assertEqual(self._build()["totals"]["uncachedInput"], 1)

	def test_endpoint_reads_the_session_user_only(self):
		_turn(USER_A, tokens_in=3)
		_turn(USER_B, tokens_in=4000)
		frappe.set_user(USER_A)
		with patch("jarvis.chat.api.require_jarvis_access"):
			result = get_usage_dashboard(scope="workspace")
		self.assertEqual(result["scope"], "me")
		self.assertEqual(result["totals"]["uncachedInput"], 3)

	def test_monthly_counters_are_offered_only_when_no_turn_was_ever_recorded(self):
		counters = {"month": "2026-12", "totalTokens": 500_000}
		with patch.object(usage_dashboard, "_legacy_monthly_summary", return_value=counters):
			never = self._build(period="7d")
			_turn(USER_A, day=add_days(today(), -20), tokens_in=5)
			quiet_week = self._build(period="7d")
		self.assertEqual(never["legacyMonthly"], counters)
		self.assertEqual(never["totals"]["processedTokens"], 0)
		self.assertNotIn("legacyMonthly", quiet_week)
		self.assertEqual(quiet_week["totals"]["turns"], 0)

	def test_number_of_queries_does_not_grow_with_the_rows(self):
		def count() -> int:
			with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
				self._build()
			return sql.call_count

		_turn(USER_A, tokens_in=1)
		self._build()  # Loads what is cached from then on.
		one = count()
		for i in range(12):
			_turn(USER_A, tokens_in=1, model=f"model-{i}", day=add_days(today(), -i))
		self.assertEqual(count(), one)

	def test_provider_comes_from_the_reply_when_an_old_turn_has_none(self):
		conv = frappe.get_doc({"doctype": "Jarvis Conversation", "title": "usagedash"}).insert(
			ignore_permissions=True
		)
		msg = frappe.get_doc(
			{
				"doctype": "Jarvis Chat Message",
				"conversation": conv.name,
				"role": "assistant",
				"seq": 1,
				"provider": "openrouter",
			}
		).insert(ignore_permissions=True)
		turn = frappe.get_doc(
			{
				"doctype": "Jarvis Chat Turn",
				"run_id": f"usagedash-{frappe.generate_hash(length=8)}",
				"conversation": conv.name,
				"assistant_message": msg.name,
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		_turn(USER_A, run_id=turn.name, tokens_in=4)
		self.assertEqual(self._build()["models"][0]["provider"], "openrouter")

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
