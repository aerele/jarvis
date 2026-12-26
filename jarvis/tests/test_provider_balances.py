"""Regression tests for provider capabilities and live API credit balances."""

from __future__ import annotations

import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import api as chat_api
from jarvis.chat import link_fetch
from jarvis.chat import provider_balances as pb
from jarvis.chat import provider_capabilities as pc


class _MemLock:
	def acquire(self, blocking=False):
		return True

	def release(self):
		pass


class _MemCache:
	def __init__(self, *, emulate_request_cache: bool = False):
		self.store: dict[str, object] = {}
		self.emulate_request_cache = emulate_request_cache
		self.request_local: dict[str, object] = {}

	def __call__(self):
		return self

	def _ns(self, key: str) -> str:
		site = str(getattr(frappe.local, "site", None) or "default")
		return f"{site}:{key}"

	def get_value(self, key, expires=False, *, use_local_cache=True):
		ns = self._ns(key)
		if self.emulate_request_cache and use_local_cache and ns in self.request_local:
			return self.request_local[ns]
		val = self.store.get(ns)
		if self.emulate_request_cache and use_local_cache:
			self.request_local[ns] = val
		return val

	def set_value(self, key, val, expires_in_sec=None):
		ns = self._ns(key)
		self.store[ns] = val
		if self.emulate_request_cache:
			self.request_local[ns] = val

	def delete_value(self, key):
		ns = self._ns(key)
		self.store.pop(ns, None)
		self.request_local.pop(ns, None)

	def lock(self, *args, **kwargs):
		return _MemLock()

	def hget(self, name, key, generator=None):
		return generator() if callable(generator) else None


def _model_row(
	*,
	provider="openrouter",
	model="anthropic/claude-sonnet-4-6",
	api_key="sk-or-test-secret-1",
	base_url="",
	enabled=1,
	credential_type="api_key",
):
	return SimpleNamespace(
		enabled=enabled,
		provider=provider,
		model=model,
		credential_type=credential_type,
		api_key=api_key,
		base_url=base_url,
		get_password=lambda field, raise_exception=False: api_key if field == "api_key" else "",
	)


def _settings_doc(
	*, models=None, llm_auth_mode="api_key", llm_provider="", llm_model="", llm_api_key="", llm_base_url=""
):
	return SimpleNamespace(
		get=lambda k, d=None: (models or []) if k == "models" else d,
		models=models or [],
		llm_auth_mode=llm_auth_mode,
		llm_provider=llm_provider,
		llm_model=llm_model,
		llm_api_key=llm_api_key,
		llm_base_url=llm_base_url,
		get_password=lambda field, raise_exception=False: llm_api_key if field == "llm_api_key" else "",
	)


def _json_resp(status: int, payload, headers: dict | None = None):
	raw = json.dumps(payload).encode("utf-8") if not isinstance(payload, bytes) else payload
	return status, headers or {}, raw


class TestProviderCapabilities(FrappeTestCase):
	def test_aliases_and_unknown_providers(self):
		self.assertEqual(pc.canonical_provider("claude"), "anthropic")
		self.assertEqual(pc.canonical_provider("codex"), "openai")
		self.assertEqual(pc.canonical_provider("gemini"), "google")
		self.assertEqual(pc.canonical_provider("antigravity"), "google")
		self.assertEqual(pc.canonical_provider("grok"), "xai")
		self.assertEqual(pc.canonical_provider("kimi"), "moonshot")
		self.assertEqual(pc.canonical_provider("zai_coding"), "zai")
		self.assertEqual(pc.canonical_provider("vertex_ai"), "google_vertex")
		self.assertEqual(pc.canonical_provider("bedrock"), "aws_bedrock")
		self.assertEqual(pc.canonical_provider("deepseek_api"), "deepseek")

		custom = pc.get_provider_capability("my_future_provider")
		self.assertTrue(custom.supports_recorded_usage)
		self.assertFalse(custom.supports_api_balance)
		self.assertFalse(custom.supports_subscription_usage)

	def test_independent_capabilities(self):
		or_cap = pc.get_provider_capability("openrouter")
		self.assertTrue(or_cap.supports_api_balance)
		self.assertTrue(or_cap.supports_key_limit)
		self.assertFalse(or_cap.supports_subscription_usage)

		ds_cap = pc.get_provider_capability("deepseek")
		self.assertTrue(ds_cap.supports_api_balance)
		self.assertFalse(ds_cap.supports_key_limit)

		oa_cap = pc.get_provider_capability("openai")
		self.assertTrue(oa_cap.supports_subscription_usage)
		self.assertFalse(oa_cap.supports_api_balance)

		ol_cap = pc.get_provider_capability("ollama")
		self.assertTrue(ol_cap.supports_recorded_usage)
		self.assertFalse(ol_cap.supports_pricing)
		self.assertFalse(ol_cap.supports_api_balance)


class TestProviderBalances(FrappeTestCase):
	def setUp(self):
		self.mem = _MemCache()
		self.settings = _settings_doc()
		patches = (
			patch.object(pb.frappe, "cache", self.mem),
			patch("frappe.get_cached_doc", side_effect=lambda *a, **kw: self.settings),
			patch.object(pb, "has_jarvis_admin_access", return_value=True),
		)
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def test_ordinary_member_receives_unauthorized_and_never_calls_upstream(self):
		self.settings = _settings_doc(
			models=[_model_row(provider="deepseek", model="deepseek-flash", api_key="sk-ds-1")]
		)
		with (
			patch.object(pb, "has_jarvis_admin_access", return_value=False),
			patch.object(pb.link_fetch, "request_pinned") as req,
		):
			res = pb.get_provider_balances(user="member@example.test")
		req.assert_not_called()
		self.assertFalse(res["authorized"])
		self.assertEqual(res["providers"], [])

	def test_guest_rejected_by_endpoint(self):
		orig = frappe.session.user
		try:
			frappe.set_user("Guest")
			with self.assertRaises(frappe.PermissionError):
				chat_api.get_provider_balances()
		finally:
			frappe.set_user(orig)

	def test_openrouter_credits_and_key_limit_separate_with_decimal_precision(self):
		self.settings = _settings_doc(
			models=[
				_model_row(
					provider="openrouter", model="anthropic/claude-sonnet-4-6", api_key="sk-or-mgmt-1"
				),
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-mgmt-1"),
			]
		)
		calls = []

		def _fake_req(url, **kw):
			calls.append(url)
			if url.endswith("/api/v1/key"):
				return _json_resp(
					200,
					{
						"data": {
							"name": "Workspace Prod",
							"label": "sk-or-v1-abc...xyz",
							"limit": 100.0,
							"limit_remaining": 65.0,
							"limit_reset": "monthly",
							"usage": 120.0,
							"usage_monthly": 35.0,
							"is_free_tier": False,
						}
					},
				)
			if url.endswith("/api/v1/credits"):
				return _json_resp(200, {"data": {"total_credits": 100.0, "total_usage": 87.55}})
			raise AssertionError(url)

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res = pb.get_provider_balances()

		# Two models sharing one key -> deduplicated into 1 card and 1 /key + 1 /credits call.
		self.assertEqual(calls, ["https://openrouter.ai/api/v1/key", "https://openrouter.ai/api/v1/credits"])
		self.assertEqual(len(res["providers"]), 1)
		row = res["providers"][0]
		self.assertEqual(row["provider"], "openrouter")
		self.assertEqual(row["accountLabel"], "Workspace Prod")
		self.assertEqual(row["models"], ["anthropic/claude-sonnet-4-6", "openai/gpt-5.5"])
		# Decimal("100.0") - Decimal("87.55") == 12.45 (no float drift), separate from 65.0 key allowance.
		self.assertEqual(row["balance"]["remaining"], 12.45)
		self.assertEqual(row["spendingLimit"]["remaining"], 65.0)
		self.assertEqual(row["spendingLimit"]["period"], "monthly")
		self.assertNotIn("sk-or-mgmt-1", json.dumps(res))
		self.assertNotIn("sk-or-v1-abc", json.dumps(res))

	def test_openrouter_standard_key_403_credits_preserves_key_limit_and_unlimited_key(self):
		self.settings = _settings_doc(models=[_model_row(provider="openrouter", api_key="sk-or-std-1")])

		def _fake_req(url, **kw):
			if url.endswith("/api/v1/key"):
				return _json_resp(
					200,
					{
						"data": {
							"name": "sk-or-v1-should-mask",
							"limit": None,
							"limit_remaining": None,
							"limit_reset": None,
							"usage": 4.25,
						}
					},
				)
			return _json_resp(403, {"error": {"message": "Management key required"}})

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res = pb.get_provider_balances()

		row = res["providers"][0]
		self.assertEqual(row["status"], "available")
		self.assertEqual(row["balanceStatus"], "not_authorized")
		self.assertIsNone(row["balance"])
		self.assertTrue(row["spendingLimit"]["unlimited"])
		self.assertEqual(row["spendingLimit"]["used"], 4.25)
		self.assertEqual(row["accountLabel"], "Workspace account")

	def test_deepseek_multicurrency_and_no_double_counting(self):
		self.settings = _settings_doc(
			models=[_model_row(provider="deepseek", model="deepseek-flash", api_key="sk-ds-1")]
		)
		payload = {
			"is_available": True,
			"balance_infos": [
				{
					"currency": "CNY",
					"total_balance": "110.00",
					"granted_balance": "10.00",
					"topped_up_balance": "100.00",
				},
				{
					"currency": "USD",
					"total_balance": "0.0005",
					"granted_balance": "0.00",
					"topped_up_balance": "0.0005",
				},
			],
		}
		with patch.object(pb.link_fetch, "request_pinned", return_value=_json_resp(200, payload)):
			res = pb.get_provider_balances()

		row = res["providers"][0]
		self.assertEqual(row["provider"], "deepseek")
		self.assertEqual(len(row["balances"]), 2)
		self.assertEqual(row["balance"]["currency"], "USD")
		self.assertEqual(row["balance"]["remaining"], 0.0005)
		cny = next(b for b in row["balances"] if b["currency"] == "CNY")
		self.assertEqual(cny["remaining"], 110.0)
		self.assertEqual(cny["granted"], 10.0)
		self.assertEqual(cny["toppedUp"], 100.0)

	def test_moonshot_trusted_hosts_only_and_negative_balance(self):
		self.settings = _settings_doc(
			models=[
				_model_row(
					provider="moonshot",
					model="kimi-k3",
					api_key="sk-kimi-cn",
					base_url="https://api.moonshot.cn/v1",
				),
				_model_row(
					provider="moonshot",
					model="kimi-k3",
					api_key="sk-kimi-evil",
					base_url="https://evil.attacker.test/v1",
				),
			]
		)
		seen_urls = []

		def _fake_req(url, **kw):
			seen_urls.append(url)
			if "moonshot.cn" in url:
				return _json_resp(
					200,
					{
						"code": 0,
						"data": {"available_balance": 0, "voucher_balance": 0, "cash_balance": -1.25},
					},
				)
			return _json_resp(
				200,
				{"code": 0, "data": {"available_balance": -0.5, "voucher_balance": 0, "cash_balance": -0.5}},
			)

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res = pb.get_provider_balances()

		# Attacker base_url is ignored; Moonshot only ever calls official .cn or .ai endpoints.
		self.assertEqual(
			set(seen_urls),
			{"https://api.moonshot.cn/v1/users/me/balance", "https://api.moonshot.ai/v1/users/me/balance"},
		)
		self.assertEqual(len(res["providers"]), 2)
		cn_row = next(r for r in res["providers"] if r["balance"]["currency"] == "CNY")
		ai_row = next(r for r in res["providers"] if r["balance"]["currency"] == "USD")
		self.assertEqual(cn_row["balance"]["remaining"], 0.0)
		self.assertEqual(ai_row["balance"]["remaining"], -0.5)

	def test_rejects_malformed_boolean_nan_and_unsupported_providers_never_called(self):
		self.settings = _settings_doc(
			models=[
				_model_row(provider="openai", model="gpt-5.5", api_key="sk-oa-1"),
				_model_row(provider="anthropic", model="claude-sonnet-4-6", api_key="sk-ant-1"),
				_model_row(provider="ollama", model="llama3", api_key="local"),
				_model_row(provider="deepseek", model="deepseek-flash", api_key="sk-ds-bad"),
			]
		)
		bad_payload = {
			"balance_infos": [
				{"currency": "USD", "total_balance": True},
				{"currency": "EUR", "total_balance": "NaN"},
				{"currency": "GBP", "total_balance": "Infinity"},
				{"currency": "JPY", "total_balance": "not-a-number"},
			]
		}
		with patch.object(pb.link_fetch, "request_pinned", return_value=_json_resp(200, bad_payload)) as call:
			res = pb.get_provider_balances()

		# Only DeepSeek was called; OpenAI/Anthropic/Ollama never called.
		call.assert_called_once()
		self.assertEqual(res["providers"][0]["status"], "unavailable")
		self.assertIsNone(res["providers"][0]["balance"])

	def test_partial_outage_rate_limit_and_timeout_isolation(self):
		self.settings = _settings_doc(
			models=[
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-1"),
				_model_row(provider="deepseek", model="deepseek-flash", api_key="sk-ds-429"),
				_model_row(provider="moonshot", model="kimi-k3", api_key="sk-kimi-timeout"),
			]
		)

		def _fake_req(url, **kw):
			if "openrouter.ai/api/v1/key" in url:
				return _json_resp(200, {"data": {"limit": 50, "limit_remaining": 40, "usage": 10}})
			if "openrouter.ai/api/v1/credits" in url:
				return _json_resp(500, {"error": "server error"})
			if "deepseek.com" in url:
				return _json_resp(429, {"error": "rate limited"}, {"Retry-After": "45"})
			raise link_fetch.LinkFetchError("timeout", kind=link_fetch.ERR_CONNECT_FAILED)

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res = pb.get_provider_balances()

		by_prov = {r["provider"]: r for r in res["providers"]}
		self.assertEqual(by_prov["openrouter"]["status"], "partial")
		self.assertEqual(by_prov["openrouter"]["spendingLimit"]["remaining"], 40.0)
		self.assertEqual(by_prov["deepseek"]["status"], "rate_limited")
		self.assertEqual(by_prov["moonshot"]["status"], "temporarily_unavailable")

	def test_inflight_key_rotation_never_caches_or_returns_stale_key_balance(self):
		self.settings = _settings_doc(
			models=[_model_row(provider="deepseek", model="deepseek-flash", api_key="sk-ds-old")]
		)

		def _mutating_req(url, **kw):
			self.settings = _settings_doc(
				models=[_model_row(provider="deepseek", model="deepseek-flash", api_key="sk-ds-new")]
			)
			return _json_resp(200, {"balance_infos": [{"currency": "USD", "total_balance": "99.00"}]})

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_mutating_req):
			res1 = pb.get_provider_balances()
		self.assertEqual(res1["providers"], [])

		with patch.object(
			pb.link_fetch,
			"request_pinned",
			return_value=_json_resp(200, {"balance_infos": [{"currency": "USD", "total_balance": "12.00"}]}),
		) as call2:
			res2 = pb.get_provider_balances()
		call2.assert_called_once()
		self.assertEqual(res2["providers"][0]["balance"]["remaining"], 12.0)

	def test_cache_bypass_lock_errors_and_redis_outage(self):
		self.settings = _settings_doc(
			models=[_model_row(provider="deepseek", model="deepseek-flash", api_key="sk-ds-1")]
		)
		broken_cache = SimpleNamespace(
			get_value=lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("redis down")),
			set_value=lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("redis down")),
		)
		with (
			patch.object(pb.frappe, "cache", broken_cache),
			patch.object(
				pb.link_fetch,
				"request_pinned",
				return_value=_json_resp(
					200, {"balance_infos": [{"currency": "USD", "total_balance": "8.20"}]}
				),
			),
		):
			res = pb.get_provider_balances()
		self.assertEqual(res["providers"][0]["balance"]["remaining"], 8.2)

		@contextmanager
		def _unacquired(*a, **kw):
			yield False

		with (
			patch.object(pb, "_fetch_lock", side_effect=_unacquired),
			patch.object(pb.link_fetch, "request_pinned") as call,
		):
			res_locked = pb.get_provider_balances()
		call.assert_not_called()
		self.assertEqual(res_locked["providers"], [])

	def test_legacy_direct_api_key_mode_supported(self):
		self.settings = _settings_doc(
			models=[],
			llm_auth_mode="api_key",
			llm_provider="deepseek",
			llm_model="deepseek-flash",
			llm_api_key="sk-ds-legacy",
		)
		with patch.object(
			pb.link_fetch,
			"request_pinned",
			return_value=_json_resp(200, {"balance_infos": [{"currency": "USD", "total_balance": "5.00"}]}),
		):
			res = pb.get_provider_balances()
		self.assertEqual(len(res["providers"]), 1)
		self.assertEqual(res["providers"][0]["balance"]["remaining"], 5.0)

	def test_cache_invalidation_tenant_isolation_and_request_local_bypass(self):
		emulated = _MemCache(emulate_request_cache=True)
		self.settings = _settings_doc(
			models=[_model_row(provider="deepseek", model="deepseek-flash", api_key="sk-ds-iso")]
		)
		orig_site = getattr(frappe.local, "site", None)
		try:
			with patch.object(pb.frappe, "cache", emulated):
				frappe.local.site = "tenant-one.test"
				with patch.object(
					pb.link_fetch,
					"request_pinned",
					return_value=_json_resp(
						200, {"balance_infos": [{"currency": "USD", "total_balance": "11.00"}]}
					),
				) as c1:
					r1 = pb.get_provider_balances()
					r1_cached = pb.get_provider_balances()
				c1.assert_called_once()
				self.assertEqual(r1["providers"][0]["balance"]["remaining"], 11.0)
				self.assertEqual(r1_cached["providers"][0]["balance"]["remaining"], 11.0)

				# Different tenant never sees tenant-one's cached balance.
				frappe.local.site = "tenant-two.test"
				with patch.object(
					pb.link_fetch,
					"request_pinned",
					return_value=_json_resp(
						200, {"balance_infos": [{"currency": "USD", "total_balance": "22.00"}]}
					),
				) as c2:
					r2 = pb.get_provider_balances()
				c2.assert_called_once()
				self.assertEqual(r2["providers"][0]["balance"]["remaining"], 22.0)

				# Simulate worker-2 rotating generation directly in shared store (bypassing request_local).
				frappe.local.site = "tenant-one.test"
				gen_key = pb._generation_key("tenant-one.test")
				self.assertIsNone(emulated.get_value(gen_key))
				emulated.store[emulated._ns(gen_key)] = "worker2-gen"
				with patch.object(
					pb.link_fetch,
					"request_pinned",
					return_value=_json_resp(
						200, {"balance_infos": [{"currency": "USD", "total_balance": "33.00"}]}
					),
				) as c3:
					r3 = pb.get_provider_balances()
				c3.assert_called_once()
				self.assertEqual(r3["providers"][0]["balance"]["remaining"], 33.0)
		finally:
			frappe.local.site = orig_site

	def test_openrouter_401_and_zero_balance_and_moonshot_bad_code(self):
		self.settings = _settings_doc(
			models=[
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-bad"),
				_model_row(provider="deepseek", model="deepseek-flash", api_key="sk-ds-zero"),
				_model_row(provider="moonshot", model="kimi-k3", api_key="sk-kimi-err"),
			]
		)

		def _fake_req(url, **kw):
			if "openrouter.ai" in url:
				return _json_resp(401, {"error": "invalid api key"})
			if "deepseek.com" in url:
				return _json_resp(
					200,
					{"is_available": False, "balance_infos": [{"currency": "USD", "total_balance": "0.00"}]},
				)
			return _json_resp(200, {"code": 401, "data": {"available_balance": 99}})

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res = pb.get_provider_balances()
		by_prov = {r["provider"]: r for r in res["providers"]}
		self.assertEqual(by_prov["openrouter"]["status"], "not_authorized")
		self.assertIsNone(by_prov["openrouter"]["balance"])
		self.assertEqual(by_prov["deepseek"]["balance"]["remaining"], 0.0)
		self.assertFalse(by_prov["deepseek"]["isAvailable"])
		self.assertEqual(by_prov["moonshot"]["status"], "unavailable")

	def test_openrouter_missing_or_invalid_limit_never_reported_as_unlimited(self):
		self.settings = _settings_doc(
			models=[
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-empty"),
				_model_row(provider="openrouter", model="anthropic/claude-sonnet-4-6", api_key="sk-or-bad"),
			]
		)

		def _fake_req(url, **kw):
			secret = (kw.get("headers") or {}).get("Authorization", "")
			if url.endswith("/api/v1/credits"):
				return _json_resp(403, {"error": "management key required"})
			if "sk-or-empty" in secret:
				return _json_resp(200, {"data": {}})
			return _json_resp(200, {"data": {"limit": "invalid", "usage": 12.5}})

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res = pb.get_provider_balances()

		empty_row, bad_row = res["providers"]
		self.assertIsNone(empty_row["spendingLimit"])
		self.assertEqual(empty_row["status"], "unavailable")

		self.assertIsNotNone(bad_row["spendingLimit"])
		self.assertFalse(bad_row["spendingLimit"]["unlimited"])
		self.assertIsNone(bad_row["spendingLimit"]["limit"])
		self.assertIsNone(bad_row["spendingLimit"]["remaining"])
		self.assertEqual(bad_row["spendingLimit"]["used"], 12.5)

	def test_openrouter_monthly_limit_does_not_substitute_lifetime_usage(self):
		self.settings = _settings_doc(
			models=[_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-monthly")]
		)

		def _fake_req(url, **kw):
			if url.endswith("/api/v1/key"):
				return _json_resp(
					200,
					{
						"data": {
							"name": "Monthly Capped Key",
							"limit": 100.0,
							"limit_reset": "monthly",
							"usage": 430.0,
							# usage_monthly and limit_remaining intentionally absent
						}
					},
				)
			return _json_resp(403, {"error": "management key required"})

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res = pb.get_provider_balances()

		sl = res["providers"][0]["spendingLimit"]
		self.assertFalse(sl["unlimited"])
		self.assertEqual(sl["limit"], 100.0)
		self.assertEqual(sl["period"], "monthly")
		self.assertIsNone(sl["used"])
		self.assertIsNone(sl["remaining"])

	def test_openrouter_credits_429_retry_delay_independent_of_key_cache(self):
		self.settings = _settings_doc(
			models=[_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-rl")]
		)
		clock = {"t": 1000.0}
		calls: list[str] = []
		cred_responses = [
			_json_resp(429, {"error": "rate limited"}, {"Retry-After": "600"}),
			_json_resp(200, {"data": {"total_credits": 50.0, "total_usage": 37.55}}),
		]

		def _fake_req(url, **kw):
			calls.append(url)
			if url.endswith("/api/v1/key"):
				return _json_resp(
					200,
					{
						"data": {
							"name": "Key A",
							"limit": 100.0,
							"limit_remaining": 65.0,
							"limit_reset": "monthly",
							"usage_monthly": 35.0,
						}
					},
				)
			return cred_responses.pop(0)

		with (
			patch.object(pb.time, "time", side_effect=lambda: clock["t"]),
			patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req),
		):
			# Initial fetch: /key -> 200, /credits -> 429 Retry-After: 600.
			r1 = pb.get_provider_balances()
			self.assertEqual(
				calls, ["https://openrouter.ai/api/v1/key", "https://openrouter.ai/api/v1/credits"]
			)
			self.assertEqual(r1["providers"][0]["status"], "partial")
			self.assertEqual(r1["providers"][0]["balanceStatus"], "rate_limited")
			self.assertEqual(r1["providers"][0]["spendingLimit"]["remaining"], 65.0)

			# At t=1250 (after /key 180s TTL, STILL within /credits 600s cooldown):
			# only /key is refreshed; /credits must NOT be called!
			clock["t"] = 1250.0
			calls.clear()
			r2 = pb.get_provider_balances()
			self.assertEqual(calls, ["https://openrouter.ai/api/v1/key"])
			self.assertEqual(r2["providers"][0]["status"], "partial")
			self.assertEqual(r2["providers"][0]["balanceStatus"], "rate_limited")
			self.assertEqual(r2["providers"][0]["spendingLimit"]["remaining"], 65.0)

			# At t=1650 (past 600s Retry-After AND /key 180s TTL): both refresh and credits recover.
			clock["t"] = 1650.0
			calls.clear()
			r3 = pb.get_provider_balances()
			self.assertEqual(
				calls, ["https://openrouter.ai/api/v1/key", "https://openrouter.ai/api/v1/credits"]
			)
			self.assertEqual(r3["providers"][0]["status"], "available")
			self.assertEqual(r3["providers"][0]["balance"]["remaining"], 12.45)
			self.assertEqual(r3["providers"][0]["spendingLimit"]["remaining"], 65.0)

	def test_multiple_keys_sharing_verified_billing_account_deduplicate_balance_only(self):
		self.settings = _settings_doc(
			models=[
				_model_row(provider="openrouter", model="anthropic/claude-sonnet-4-6", api_key="sk-or-prod"),
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-dev"),
			]
		)

		def _fake_req(url, **kw):
			secret = (kw.get("headers") or {}).get("Authorization", "")
			if url.endswith("/api/v1/credits"):
				return _json_resp(200, {"data": {"total_credits": 100.0, "total_usage": 87.55}})
			if "sk-or-prod" in secret:
				return _json_resp(
					200,
					{
						"data": {
							"name": "Prod Key",
							"organization_id": "org-shared-123",
							"limit": 100.0,
							"limit_remaining": 65.0,
							"limit_reset": "monthly",
							"usage_monthly": 35.0,
						}
					},
				)
			return _json_resp(
				200,
				{
					"data": {
						"name": "Dev Key",
						"organization_id": "org-shared-123",
						"limit": 20.0,
						"limit_remaining": 18.0,
						"limit_reset": "monthly",
						"usage_monthly": 2.0,
					}
				},
			)

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res = pb.get_provider_balances()

		self.assertEqual(len(res["providers"]), 2)
		prod, dev = res["providers"]
		self.assertEqual(prod["accountLabel"], "Prod Key")
		self.assertEqual(prod["balance"]["remaining"], 12.45)
		self.assertEqual(prod["spendingLimit"]["remaining"], 65.0)
		self.assertFalse(prod.get("balanceDeduplicated", False))

		# Shared account balance is NOT duplicated on Dev Key, while Dev Key's own spending limit stays separate.
		self.assertEqual(dev["accountLabel"], "Dev Key")
		self.assertIsNone(dev["balance"])
		self.assertEqual(dev["balances"], [])
		self.assertTrue(dev["balanceDeduplicated"])
		self.assertEqual(dev["sharedAccountId"], prod["accountId"])
		self.assertEqual(dev["spendingLimit"]["limit"], 20.0)
		self.assertEqual(dev["spendingLimit"]["remaining"], 18.0)

	def test_same_creator_owner_or_user_id_never_deduplicates_independent_accounts(self):
		# Same creator_id, owner_id, and user_id across two keys with distinct balances ($10 vs $20)
		# must NEVER discard Account B's balance.
		self.settings = _settings_doc(
			models=[
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-acct-a"),
				_model_row(
					provider="openrouter", model="anthropic/claude-sonnet-4-6", api_key="sk-or-acct-b"
				),
			]
		)

		def _fake_req(url, **kw):
			secret = (kw.get("headers") or {}).get("Authorization", "")
			is_a = "sk-or-acct-a" in secret
			if url.endswith("/api/v1/key"):
				return _json_resp(
					200,
					{
						"data": {
							"name": "Account A" if is_a else "Account B",
							"creator_id": "user-same-1",
							"owner_id": "owner-same-1",
							"user_id": "uid-same-1",
							"limit": 50.0,
							"limit_remaining": 40.0 if is_a else 30.0,
						}
					},
				)
			return _json_resp(
				200,
				{"data": {"total_credits": 10.0 if is_a else 20.0, "total_usage": 0.0}},
			)

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res = pb.get_provider_balances()

		self.assertEqual(len(res["providers"]), 2)
		row_a, row_b = res["providers"]
		self.assertEqual(row_a["balance"]["remaining"], 10.0)
		self.assertEqual(row_b["balance"]["remaining"], 20.0)
		self.assertFalse(row_a.get("balanceDeduplicated", False))
		self.assertFalse(row_b.get("balanceDeduplicated", False))
		self.assertFalse(row_a["billingIdentityVerified"])
		self.assertFalse(row_b["billingIdentityVerified"])

	def test_two_independent_organizations_managed_by_one_user_stay_separate(self):
		self.settings = _settings_doc(
			models=[
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-org-1"),
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-org-2"),
			]
		)

		def _fake_req(url, **kw):
			secret = (kw.get("headers") or {}).get("Authorization", "")
			is_1 = "sk-or-org-1" in secret
			if url.endswith("/api/v1/key"):
				return _json_resp(
					200,
					{
						"data": {
							"name": "Org 1 Key" if is_1 else "Org 2 Key",
							"user_id": "manager-user-1",
							"organization_id": "org-alpha" if is_1 else "org-beta",
							"limit": 100.0,
							"limit_remaining": 90.0 if is_1 else 80.0,
						}
					},
				)
			return _json_resp(200, {"data": {"total_credits": 10.0 if is_1 else 25.0, "total_usage": 0.0}})

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res = pb.get_provider_balances()

		self.assertEqual(len(res["providers"]), 2)
		self.assertEqual(res["providers"][0]["balance"]["remaining"], 10.0)
		self.assertEqual(res["providers"][1]["balance"]["remaining"], 25.0)
		self.assertFalse(res["providers"][1].get("balanceDeduplicated", False))
		self.assertTrue(res["providers"][0]["billingIdentityVerified"])
		self.assertTrue(res["providers"][1]["billingIdentityVerified"])

	def test_account_ref_alone_not_treated_as_verified_billing_account_and_regional_accounts_separate(self):
		row1 = _model_row(
			provider="moonshot",
			model="kimi-k3",
			api_key="sk-kimi-us",
			base_url="https://api.moonshot.ai/v1",
		)
		row1.account_ref = "shared-label-ref"
		row2 = _model_row(
			provider="moonshot",
			model="kimi-k3",
			api_key="sk-kimi-cn",
			base_url="https://api.moonshot.cn/v1",
		)
		row2.account_ref = "shared-label-ref"
		row3 = _model_row(
			provider="moonshot",
			model="kimi-k3",
			api_key="sk-kimi-us-2",
			base_url="https://api.moonshot.ai/v1",
		)
		row3.account_ref = "shared-label-ref"
		self.settings = _settings_doc(models=[row1, row2, row3])

		def _fake_req(url, **kw):
			secret = (kw.get("headers") or {}).get("Authorization", "")
			if "moonshot.cn" in url:
				return _json_resp(200, {"code": 0, "data": {"available_balance": 50.0, "user_id": "u1"}})
			if "sk-kimi-us-2" in secret:
				return _json_resp(200, {"code": 0, "data": {"available_balance": 30.0, "user_id": "u1"}})
			return _json_resp(200, {"code": 0, "data": {"available_balance": 15.0, "user_id": "u1"}})

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res = pb.get_provider_balances()

		self.assertEqual(len(res["providers"]), 3)
		self.assertEqual([r["balance"]["remaining"] for r in res["providers"]], [15.0, 50.0, 30.0])
		self.assertEqual([r["balance"]["currency"] for r in res["providers"]], ["USD", "CNY", "USD"])
		self.assertTrue(all(not r.get("balanceDeduplicated", False) for r in res["providers"]))
		self.assertTrue(all(not r["billingIdentityVerified"] for r in res["providers"]))

	def test_billing_account_id_wins_over_organization_id_and_account_replacement_rotates_opaque_id(self):
		# Even inside one organization_id, explicit distinct billing_account_ids stay separate,
		# and replacing an API key produces a new stable opaque accountId.
		self.settings = _settings_doc(
			models=[
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-1"),
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-2"),
			]
		)

		def _fake_req(url, **kw):
			secret = (kw.get("headers") or {}).get("Authorization", "")
			is_1 = "sk-or-1" in secret or "sk-or-replaced" in secret
			if url.endswith("/api/v1/key"):
				return _json_resp(
					200,
					{
						"data": {
							"name": "Key 1" if is_1 else "Key 2",
							"organization_id": "org-shared",
							"billing_account_id": "bill-A" if is_1 else "bill-B",
							"limit": 100.0,
							"limit_remaining": 90.0,
						}
					},
				)
			return _json_resp(200, {"data": {"total_credits": 10.0 if is_1 else 20.0, "total_usage": 0.0}})

		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res1 = pb.get_provider_balances()

		self.assertEqual(len(res1["providers"]), 2)
		self.assertEqual(res1["providers"][0]["balance"]["remaining"], 10.0)
		self.assertEqual(res1["providers"][1]["balance"]["remaining"], 20.0)
		old_id_1 = res1["providers"][0]["accountId"]
		self.assertNotIn("sk-or-1", old_id_1)
		self.assertNotIn("bill-A", old_id_1)

		# Replace first key -> opaque accountId changes even though ordinal position is still 0
		self.settings = _settings_doc(
			models=[
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-replaced"),
				_model_row(provider="openrouter", model="openai/gpt-5.5", api_key="sk-or-2"),
			]
		)
		with patch.object(pb.link_fetch, "request_pinned", side_effect=_fake_req):
			res2 = pb.get_provider_balances()

		new_id_1 = res2["providers"][0]["accountId"]
		self.assertNotEqual(old_id_1, new_id_1)
		self.assertEqual(res2["providers"][1]["accountId"], res1["providers"][1]["accountId"])
