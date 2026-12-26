"""Tests for the subscription plan-limit read (jarvis.chat.subscription_usage).

The admin call is always patched: these tests check what the bench does with
the answer (and with no answer), never the fleet agent.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import subscription_usage as su

GOOD = {
	"providers": [
		{
			"provider": "anthropic",
			"plan": "Max",
			"windows": {
				"five_hour": {"used_pct": 42.04, "resets_at": "2099-12-18T15:10:00Z"},
				"weekly": {"used_pct": 18, "resets_at": "2099-12-21T00:00:00+00:00"},
			},
		}
	]
}

GOOD_OPENAI = {
	"providers": [
		{
			"provider": "openai",
			"plan": "Pro",
			"windows": {
				"five_hour": {"used_pct": 12.5, "resets_at": "2099-12-18T16:00:00Z"},
				"weekly": {"used_pct": 33.0, "resets_at": "2099-12-22T00:00:00Z"},
			},
		}
	]
}


class _MemLock:
	def acquire(self, blocking=False):
		return True

	def release(self):
		pass


class _MemCache:
	"""Minimal site-isolated in-memory cache double with request-local cache simulation."""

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


def _settings_doc(*, models=None, llm_auth_mode="api_key", llm_provider="", llm_model="", oauth_at=None):
	return SimpleNamespace(
		get=lambda k, d=None: (models or []) if k == "models" else d,
		models=models or [],
		llm_auth_mode=llm_auth_mode,
		llm_provider=llm_provider,
		llm_model=llm_model,
		llm_oauth_connected_at=oauth_at,
		llm_oauth_account_email="",
		llm_pool_synced_at=None,
		llm_direct_synced_at=None,
		last_sync_status="",
	)


def _sub_model_row(
	*,
	model="claude-sonnet-4",
	provider="anthropic",
	upstream="anthropic",
	account_ref="SUB_1",
	oauth_blob="secret-token-1",
	enabled=1,
	credential_type="subscription",
	accounts=None,
):
	if accounts is None:
		accounts = [
			{
				"upstream": upstream,
				"account_ref": account_ref,
				"label": "Work",
				"oauth_blob": oauth_blob,
			}
		]
	return SimpleNamespace(
		enabled=enabled,
		model=model,
		provider=provider,
		credential_type=credential_type,
		rotation="sticky",
		subscription_accounts=json.dumps(accounts) if accounts else "",
		accounts=accounts,
	)


class TestCleanProviders(FrappeTestCase):
	def test_keeps_the_shown_fields_only(self):
		rows = su.clean_providers(
			{
				"providers": [
					{
						**GOOD["providers"][0],
						"access_token": "sk-should-never-pass",
						"windows": {
							**GOOD["providers"][0]["windows"],
							"opus_weekly": {"used_pct": 5},
						},
					}
				]
			}
		)
		self.assertEqual(
			rows,
			[
				{
					"provider": "anthropic",
					"plan": "Max",
					"windows": {
						"five_hour": {"used_pct": 42.0, "resets_at": "2099-12-18T15:10:00Z"},
						"weekly": {"used_pct": 18.0, "resets_at": "2099-12-21T00:00:00+00:00"},
					},
				}
			],
		)

	def test_clamps_percent_and_drops_bad_reset_times(self):
		rows = su.clean_providers(
			{
				"providers": [
					{
						"provider": "openai",
						"windows": {
							"five_hour": {"used_pct": 140, "resets_at": "soon"},
							"weekly": {"used_pct": -3, "resets_at": 1766000000},
						},
					}
				]
			}
		)
		self.assertEqual(rows[0]["windows"]["five_hour"], {"used_pct": 100.0, "resets_at": None})
		self.assertEqual(rows[0]["windows"]["weekly"], {"used_pct": 0.0, "resets_at": None})
		self.assertIsNone(rows[0]["plan"])

	def test_drops_non_finite_boolean_and_null_percentages(self):
		rows = su.clean_providers(
			{
				"providers": [
					{
						"provider": "anthropic",
						"windows": {
							"five_hour": {"used_pct": float("inf")},
							"weekly": {"used_pct": float("-inf")},
						},
					},
					{
						"provider": "openai",
						"windows": {
							"five_hour": {"used_pct": True},
							"weekly": {"used_pct": float("nan")},
						},
					},
				]
			}
		)
		self.assertEqual(rows, [])

	def test_drops_unknown_providers_duplicates_and_rows_without_windows(self):
		rows = su.clean_providers(
			{
				"providers": [
					{"provider": "xai", "windows": {"five_hour": {"used_pct": 1}}},
					{"provider": "openai", "windows": {}},
					{"provider": "openai", "windows": {"weekly": {"used_pct": "n/a"}}},
					{"provider": "anthropic", "windows": {"weekly": {"used_pct": 3}}},
					{"provider": "anthropic", "windows": {"weekly": {"used_pct": 9}}},
					"junk",
				]
			}
		)
		self.assertEqual([r["provider"] for r in rows], ["anthropic"])
		self.assertEqual(rows[0]["windows"]["weekly"]["used_pct"], 3.0)

	def test_any_shape_that_is_not_a_provider_list_gives_nothing(self):
		for payload in (None, [], "x", {"providers": "x"}, {"providers": None}):
			self.assertEqual(su.clean_providers(payload), [])


class TestGetPlanUsage(FrappeTestCase):
	def setUp(self):
		su.invalidate_plan_usage_cache()

	def tearDown(self):
		su.invalidate_plan_usage_cache()

	def _connected(self, providers):
		return patch.object(su, "connected_plan_providers", return_value=providers)

	def test_no_subscription_means_no_admin_call(self):
		with self._connected([]), patch("jarvis.admin_client.post_subscription_usage") as call:
			self.assertEqual(su.get_plan_usage(), {"providers": []})
		call.assert_not_called()

	def test_a_failed_call_gives_no_limits_and_is_logged_once_an_hour(self):
		throttle = f"{su.CACHE_KEY}:failure-logged:{su._site_name()}"
		frappe.cache.delete_value(throttle)
		self.addCleanup(frappe.cache.delete_value, throttle)
		with (
			self._connected(["anthropic"]),
			patch("jarvis.admin_client.post_subscription_usage", side_effect=RuntimeError("no such call")),
			patch("frappe.log_error") as log,
		):
			self.assertEqual(su.get_plan_usage(), {"providers": []})
			su.invalidate_plan_usage_cache()
			self.assertEqual(su.get_plan_usage(), {"providers": []})
		log.assert_called_once()
		self.assertIn("RuntimeError: no such call", log.call_args.kwargs["message"])

	def test_only_connected_providers_are_shown(self):
		answer = {
			"providers": [
				GOOD["providers"][0],
				{"provider": "openai", "windows": {"weekly": {"used_pct": 1}}},
			]
		}
		with (
			self._connected(["openai"]),
			patch("jarvis.admin_client.post_subscription_usage", return_value=answer),
		):
			self.assertEqual([p["provider"] for p in su.get_plan_usage()["providers"]], ["openai"])

	def test_answer_is_cached_for_the_workspace(self):
		with (
			self._connected(["anthropic"]),
			patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD) as call,
		):
			first = su.get_plan_usage()
			second = su.get_plan_usage()
		self.assertEqual(first, second)
		self.assertEqual(len(first["providers"]), 1)
		call.assert_called_once()


class TestReadPlanUsage(FrappeTestCase):
	"""What the page's request gets: the cache, never a wait for the provider."""

	def setUp(self):
		su.invalidate_plan_usage_cache()
		self.addCleanup(su.invalidate_plan_usage_cache)
		for target, name in (
			("frappe.enqueue", "enqueue"),
			("jarvis.admin_client.post_subscription_usage", "call"),
		):
			p = patch(target)
			setattr(self, name, p.start())
			self.addCleanup(p.stop)
		p = patch.object(su, "connected_plan_providers", return_value=["anthropic"])
		self.connected = p.start()
		self.addCleanup(p.stop)
		self.call.return_value = GOOD

	def test_nothing_cached_queues_one_job_and_answers_at_once(self):
		self.assertEqual(su.read_plan_usage(), {"providers": [], "refreshing": True})
		self.call.assert_not_called()
		self.enqueue.assert_called_once()
		job = self.enqueue.call_args
		self.assertEqual(job.args, ("jarvis.chat.subscription_usage.refresh_plan_usage",))
		self.assertTrue(job.kwargs["deduplicate"])
		self.assertIn(su._site_name(), job.kwargs["job_id"])

	def test_the_job_fills_what_the_page_reads(self):
		su.refresh_plan_usage()
		out = su.read_plan_usage()
		self.assertFalse(out["refreshing"])
		self.assertEqual(out["providers"][0]["windows"]["five_hour"]["used_pct"], 42.0)
		self.assertEqual(out["cacheTtlSeconds"], su.CACHE_TTL_S)
		self.enqueue.assert_not_called()

	def test_a_recent_failure_is_not_retried_by_page_opens(self):
		self.call.side_effect = RuntimeError("provider down")
		with patch("frappe.log_error"):
			su.refresh_plan_usage()
		self.assertEqual(su.read_plan_usage(), {"providers": [], "refreshing": False})
		self.enqueue.assert_not_called()

	def test_a_newly_connected_provider_shows_the_others_meanwhile(self):
		su.refresh_plan_usage()
		self.connected.return_value = ["anthropic", "openai"]
		out = su.read_plan_usage()
		self.assertEqual([p["provider"] for p in out["providers"]], ["anthropic"])
		self.assertTrue(out["refreshing"])

	def test_no_subscription_queues_nothing(self):
		self.connected.return_value = []
		self.assertEqual(su.read_plan_usage(), {"providers": [], "refreshing": False})
		self.enqueue.assert_not_called()


class TestSubscriptionCacheInvalidation(FrappeTestCase):
	def setUp(self):
		# The in-memory cache below cannot serve a real Error Log insert.
		p = patch.object(su, "_log_failed_read")
		p.start()
		self.addCleanup(p.stop)
		self.mem = _MemCache()
		self.settings = _settings_doc()
		patches = (
			patch.object(su.frappe, "cache", self.mem),
			patch("frappe.get_cached_doc", side_effect=lambda *a, **kw: self.settings),
		)
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def test_switching_from_claude_to_chatgpt_never_returns_claude(self):
		self.settings = _settings_doc(
			models=[_sub_model_row(model="claude-sonnet-4", upstream="anthropic", account_ref="SUB_C1")]
		)
		with patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD):
			res1 = su.get_plan_usage()
		self.assertEqual([p["provider"] for p in res1["providers"]], ["anthropic"])

		# Disconnect Claude and connect ChatGPT
		self.settings = _settings_doc(
			models=[
				_sub_model_row(model="gpt-5.4", provider="openai", upstream="openai", account_ref="SUB_O1")
			]
		)
		with patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD_OPENAI) as call:
			res2 = su.get_plan_usage()
		call.assert_called_once()
		self.assertEqual([p["provider"] for p in res2["providers"]], ["openai"])

	def test_same_provider_account_replacement_invalidates_cache_and_hides_secrets(self):
		secret_1 = "sk-ant-oat01-super-secret-one"
		secret_2 = "sk-ant-oat01-super-secret-two"
		self.settings = _settings_doc(models=[_sub_model_row(account_ref="SUB_A1", oauth_blob=secret_1)])
		with patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD):
			res1 = su.get_plan_usage()
		self.assertEqual(res1["providers"][0]["windows"]["five_hour"]["used_pct"], 42.0)

		# Verify no raw secret appears in any cache key
		for k in self.mem.store:
			self.assertNotIn(secret_1, k)
			self.assertNotIn("super-secret", k)

		# Replace with a second Anthropic account
		self.settings = _settings_doc(models=[_sub_model_row(account_ref="SUB_A2", oauth_blob=secret_2)])
		updated = {
			"providers": [
				{
					"provider": "anthropic",
					"plan": "Pro",
					"windows": {"five_hour": {"used_pct": 5.0, "resets_at": "2099-12-18T19:00:00Z"}},
				}
			]
		}
		with patch("jarvis.admin_client.post_subscription_usage", return_value=updated) as call:
			res2 = su.get_plan_usage()
		call.assert_called_once()
		self.assertEqual(res2["providers"][0]["windows"]["five_hour"]["used_pct"], 5.0)
		self.assertEqual(res2["providers"][0]["plan"], "Pro")

	def test_disconnecting_or_switching_to_api_key_hides_immediately(self):
		self.settings = _settings_doc(models=[_sub_model_row()])
		with patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD):
			self.assertEqual(len(su.get_plan_usage()["providers"]), 1)

		# Switch to API key
		self.settings = _settings_doc(models=[_sub_model_row(credential_type="api_key", accounts=[])])
		with patch("jarvis.admin_client.post_subscription_usage") as call:
			self.assertEqual(su.get_plan_usage(), {"providers": []})
		call.assert_not_called()

	def test_adding_second_provider_shows_it_despite_existing_negative_cache(self):
		self.settings = _settings_doc(models=[_sub_model_row(upstream="anthropic")])
		with patch("jarvis.admin_client.post_subscription_usage", side_effect=RuntimeError("down")):
			self.assertEqual(su.get_plan_usage(), {"providers": []})

		# Add ChatGPT subscription
		self.settings = _settings_doc(
			models=[
				_sub_model_row(upstream="anthropic", account_ref="SUB_1"),
				_sub_model_row(model="gpt-5.4", provider="openai", upstream="openai", account_ref="SUB_2"),
			]
		)
		with patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD_OPENAI) as call:
			res = su.get_plan_usage()
		call.assert_called_once()
		self.assertEqual([p["provider"] for p in res["providers"]], ["openai"])

	def test_one_failed_provider_does_not_suppress_other_or_cache_failure_for_it(self):
		self.settings = _settings_doc(
			models=[
				_sub_model_row(upstream="anthropic", account_ref="SUB_1"),
				_sub_model_row(model="gpt-5.4", provider="openai", upstream="openai", account_ref="SUB_2"),
			]
		)
		# First call: only anthropic succeeds, openai failed upstream
		with patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD):
			res1 = su.get_plan_usage()
		self.assertEqual([p["provider"] for p in res1["providers"]], ["anthropic"])

		# Negative cache for openai uses FAILED_TTL_S, while anthropic uses CACHE_TTL_S.
		# Simulate openai negative cache expiring by advancing time / deleting openai cache key:
		for k, v in list(self.mem.store.items()):
			if isinstance(v, dict) and v.get("ok") is False:
				del self.mem.store[k]

		# Second call: openai recovers, anthropic still returned
		both = {"providers": [GOOD["providers"][0], GOOD_OPENAI["providers"][0]]}
		with patch("jarvis.admin_client.post_subscription_usage", return_value=both):
			res2 = su.get_plan_usage()
		self.assertEqual({p["provider"] for p in res2["providers"]}, {"anthropic", "openai"})

	def test_inflight_config_change_never_populates_new_connection_cache(self):
		self.settings = _settings_doc(models=[_sub_model_row(account_ref="SUB_OLD", oauth_blob="tok-old")])

		def _mutating_post():
			# While request for SUB_OLD is in flight, admin switches account to SUB_NEW.
			self.settings = _settings_doc(
				models=[_sub_model_row(account_ref="SUB_NEW", oauth_blob="tok-new")]
			)
			return GOOD

		with patch("jarvis.admin_client.post_subscription_usage", side_effect=_mutating_post):
			res1 = su.get_plan_usage()
		# Stale response for SUB_OLD is not returned or cached under SUB_NEW.
		self.assertEqual(res1, {"providers": []})

		new_payload = {
			"providers": [
				{
					"provider": "anthropic",
					"plan": "Max",
					"windows": {"five_hour": {"used_pct": 9.0, "resets_at": "2099-12-18T20:00:00Z"}},
				}
			]
		}
		with patch("jarvis.admin_client.post_subscription_usage", return_value=new_payload) as call:
			res2 = su.get_plan_usage()
		call.assert_called_once()
		self.assertEqual(res2["providers"][0]["windows"]["five_hour"]["used_pct"], 9.0)

	def test_expired_reset_window_triggers_refresh(self):
		self.settings = _settings_doc(models=[_sub_model_row()])
		expiring_soon = {
			"providers": [
				{
					"provider": "anthropic",
					"plan": "Max",
					"windows": {"five_hour": {"used_pct": 85.0, "resets_at": "2026-12-20T10:00:00Z"}},
				}
			]
		}
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760740.0),  # 09:59:00Z
			patch("jarvis.admin_client.post_subscription_usage", return_value=expiring_soon),
		):
			res1 = su.get_plan_usage()
		self.assertEqual(res1["providers"][0]["windows"]["five_hour"]["used_pct"], 85.0)

		refreshed = {
			"providers": [
				{
					"provider": "anthropic",
					"plan": "Max",
					"windows": {"five_hour": {"used_pct": 0.0, "resets_at": "2026-12-20T15:00:00Z"}},
				}
			]
		}
		# After 10:00:00Z, cached entry must be treated as expired and refreshed.
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760860.0),  # 10:01:00Z
			patch("jarvis.admin_client.post_subscription_usage", return_value=refreshed) as call,
		):
			res2 = su.get_plan_usage()
		call.assert_called_once()
		self.assertEqual(res2["providers"][0]["windows"]["five_hour"]["used_pct"], 0.0)

	def test_cache_outage_does_not_fail_get_plan_usage(self):
		self.settings = _settings_doc(models=[_sub_model_row()])
		broken_cache = SimpleNamespace(
			get_value=lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("redis down")),
			set_value=lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("redis down")),
			delete_value=lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("redis down")),
		)
		with (
			patch.object(su.frappe, "cache", broken_cache),
			patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD),
		):
			res = su.get_plan_usage()
		self.assertEqual([p["provider"] for p in res["providers"]], ["anthropic"])

	def test_tenant_isolation_across_sites(self):
		self.settings = _settings_doc(models=[_sub_model_row()])
		orig_site = getattr(frappe.local, "site", None)
		try:
			frappe.local.site = "tenant-a.test"
			with patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD):
				self.assertEqual(len(su.get_plan_usage()["providers"]), 1)

			frappe.local.site = "tenant-b.test"
			with patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD_OPENAI) as call:
				res_b = su.get_plan_usage()
			call.assert_called_once()
			self.assertEqual(res_b["providers"], [])
		finally:
			frappe.local.site = orig_site

	def test_direct_oauth_connection_is_detected(self):
		self.settings = _settings_doc(
			models=[],
			llm_auth_mode="oauth",
			llm_provider="openai",
			llm_model="gpt-5.4",
			oauth_at="2026-12-20 08:00:00",
		)
		self.assertEqual(su.connected_plan_providers(), ["openai"])

	def test_accountless_subscription_draft_is_not_connected(self):
		self.settings = _settings_doc(models=[_sub_model_row(accounts=[])])
		self.assertEqual(su.connected_plan_providers(), [])

	def test_concurrent_open_rechecks_cache_inside_lock_to_avoid_duplicate_upstream_call(self):
		self.settings = _settings_doc(models=[_sub_model_row()])
		from contextlib import contextmanager

		# Simulate another worker populating the cache while we waited to acquire the lock.
		@contextmanager
		def _lock_populated_by_peer(*args, **kwargs):
			fps = su._provider_fingerprints(["anthropic"])
			key = su._provider_cache_key("unit-test.test", "workspace", "anthropic", fps["anthropic"])
			su._write_cached_provider(key, GOOD["providers"][0], 1797760000.0)
			yield True

		orig_site = getattr(frappe.local, "site", None)
		try:
			frappe.local.site = "unit-test.test"
			with (
				patch.object(su, "_fetch_lock", side_effect=_lock_populated_by_peer),
				patch("jarvis.chat.subscription_usage.time.time", return_value=1797760005.0),
				patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD) as call,
			):
				res = su.get_plan_usage()
			call.assert_not_called()
			self.assertEqual([p["provider"] for p in res["providers"]], ["anthropic"])
		finally:
			frappe.local.site = orig_site

	def test_cached_provider_revalidates_fingerprint_when_other_provider_fetches(self):
		claude_old = _sub_model_row(
			model="claude-sonnet-4",
			provider="anthropic",
			upstream="anthropic",
			account_ref="CLAUDE_OLD",
			oauth_blob="tok-old",
		)
		claude_new = _sub_model_row(
			model="claude-sonnet-4",
			provider="anthropic",
			upstream="anthropic",
			account_ref="CLAUDE_NEW",
			oauth_blob="tok-new",
		)
		gpt_row = _sub_model_row(
			model="gpt-5.4",
			provider="openai",
			upstream="openai",
			account_ref="GPT_1",
			oauth_blob="tok-gpt",
		)
		# Prime cache with CLAUDE_OLD only.
		self.settings = _settings_doc(models=[claude_old])
		with patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD):
			res_prime = su.get_plan_usage()
		self.assertEqual(res_prime["providers"][0]["windows"]["five_hour"]["used_pct"], 42.0)

		# Connect OpenAI (cache miss) while Claude stays cached; then replace Claude while OpenAI is fetching.
		self.settings = _settings_doc(models=[claude_old, gpt_row])

		def _fetch_openai_while_claude_changes():
			self.settings = _settings_doc(models=[claude_new, gpt_row])
			return GOOD_OPENAI

		with patch(
			"jarvis.admin_client.post_subscription_usage", side_effect=_fetch_openai_while_claude_changes
		):
			res = su.get_plan_usage()

		# Previous CLAUDE_OLD data must NOT leak back alongside GPT response.
		by_prov = {p["provider"]: p for p in res["providers"]}
		self.assertNotIn("anthropic", by_prov)
		self.assertIn("openai", by_prov)

	def test_already_expired_incoming_and_cached_windows_are_rejected_and_valid_preserved(self):
		self.settings = _settings_doc(models=[_sub_model_row()])
		mixed_2020_incoming = {
			"providers": [
				{
					"provider": "anthropic",
					"plan": "Max",
					"windows": {
						"five_hour": {"used_pct": 91.0, "resets_at": "2020-01-01T00:00:00Z"},
						"weekly": {"used_pct": 22.0, "resets_at": "2099-12-21T00:00:00Z"},
					},
				}
			]
		}
		with patch("jarvis.admin_client.post_subscription_usage", return_value=mixed_2020_incoming):
			res = su.get_plan_usage()
		self.assertEqual(len(res["providers"]), 1)
		self.assertNotIn("five_hour", res["providers"][0]["windows"])
		self.assertEqual(res["providers"][0]["windows"]["weekly"]["used_pct"], 22.0)

		su.invalidate_plan_usage_cache()
		all_expired_incoming = {
			"providers": [
				{
					"provider": "anthropic",
					"plan": "Max",
					"windows": {"five_hour": {"used_pct": 91.0, "resets_at": "2020-01-01T00:00:00Z"}},
				}
			]
		}
		with patch("jarvis.admin_client.post_subscription_usage", return_value=all_expired_incoming):
			res_empty = su.get_plan_usage()
		self.assertEqual(res_empty, {"providers": []})

		# Even if a cached entry holds an already-expired timestamp (reset_ts <= fetched_at),
		# reading it must treat it as expired and trigger a fresh upstream fetch.
		fps = su._provider_fingerprints(["anthropic"])
		site = su._site_name()
		bad_key = su._provider_cache_key(site, "workspace", "anthropic", fps["anthropic"])
		su._cache_set(
			bad_key,
			{
				"ok": True,
				"fetched_at": 1797760000.0,
				"data": {
					"provider": "anthropic",
					"plan": "Max",
					"windows": {"five_hour": {"used_pct": 77.0, "resets_at": "2020-01-01T00:00:00Z"}},
				},
			},
			300,
		)
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760010.0),
			patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD) as call,
		):
			res_refreshed = su.get_plan_usage()
		call.assert_called_once()
		self.assertEqual(res_refreshed["providers"][0]["windows"]["five_hour"]["used_pct"], 42.0)

	def test_failed_lock_acquisition_does_not_call_upstream(self):
		self.settings = _settings_doc(models=[_sub_model_row()])
		from contextlib import contextmanager

		@contextmanager
		def _unacquired_lock(*args, **kwargs):
			yield False

		with (
			patch.object(su, "_fetch_lock", side_effect=_unacquired_lock),
			patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD) as call,
		):
			res = su.get_plan_usage()
		call.assert_not_called()
		self.assertEqual(res, {"providers": []})

	def test_cache_get_bypasses_request_local_cache(self):
		emulated = _MemCache(emulate_request_cache=True)
		orig_site = getattr(frappe.local, "site", None)
		self.settings = _settings_doc(models=[_sub_model_row()])
		try:
			frappe.local.site = "local-bypass.test"
			with patch.object(su.frappe, "cache", emulated):
				gen_key = su._generation_key("local-bypass.test")
				# Prime request-local cache with None/0 via default get_value call.
				self.assertIsNone(emulated.get_value(gen_key))
				# Simulate another worker rotating generation in shared store (bypassing request_local).
				emulated.store[emulated._ns(gen_key)] = "new-gen-from-worker-2"
				# _cache_get must read the shared store value, not request_local's stale None.
				self.assertEqual(su._cache_get(gen_key), "new-gen-from-worker-2")
				self.assertEqual(su._cache_generation("local-bypass.test"), "new-gen-from-worker-2")
		finally:
			frappe.local.site = orig_site


class TestFetchLockAndSiblingWindows(FrappeTestCase):
	def setUp(self):
		# The in-memory cache below cannot serve a real Error Log insert.
		p = patch.object(su, "_log_failed_read")
		p.start()
		self.addCleanup(p.stop)
		self.mem = _MemCache()
		self.settings = _settings_doc(models=[_sub_model_row()])
		patches = (
			patch.object(su.frappe, "cache", self.mem),
			patch("frappe.get_cached_doc", side_effect=lambda *a, **kw: self.settings),
		)
		for p in patches:
			p.start()
			self.addCleanup(p.stop)

	def test_fetch_lock_successful_acquisition_and_release(self):
		events = []

		class _Lock:
			def acquire(self, blocking=False):
				events.append("acquire")
				return True

			def release(self):
				events.append("release")

		fake_cache = SimpleNamespace(lock=lambda *a, **kw: _Lock())
		with patch("jarvis._redis_lock.frappe.cache", return_value=fake_cache):
			with su._fetch_lock("s1", "workspace") as acquired:
				self.assertTrue(acquired)
				events.append("body")
		self.assertEqual(events, ["acquire", "body", "release"])

	def test_fetch_lock_failed_acquisition_does_not_release(self):
		events = []

		class _Lock:
			def acquire(self, blocking=False):
				events.append("acquire_fail")
				return False

			def release(self):
				events.append("release")

		fake_cache = SimpleNamespace(lock=lambda *a, **kw: _Lock())
		with patch("jarvis._redis_lock.frappe.cache", return_value=fake_cache):
			with su._fetch_lock("s1", "workspace") as acquired:
				self.assertFalse(acquired)
				events.append("body")
		self.assertEqual(events, ["acquire_fail", "body"])

	def test_fetch_lock_unavailable_degrades_and_preserves_body_exception(self):
		class _Boom(RuntimeError):
			pass

		fake_cache = SimpleNamespace(
			lock=lambda *a, **kw: (_ for _ in ()).throw(ConnectionError("redis down"))
		)
		with patch("jarvis._redis_lock.frappe.cache", return_value=fake_cache):
			with su._fetch_lock("s1", "workspace") as acquired:
				self.assertTrue(acquired)
			with self.assertRaises(_Boom):
				with su._fetch_lock("s1", "workspace") as acquired:
					self.assertTrue(acquired)
					raise _Boom("inner error")

	def test_fetch_lock_preserves_protected_exception_and_cleans_up_owned_lock(self):
		class _ProtectedError(ValueError):
			pass

		events = []

		class _Lock:
			def acquire(self, blocking=False):
				events.append("acquire")
				return True

			def release(self):
				events.append("release")

		fake_cache = SimpleNamespace(lock=lambda *a, **kw: _Lock())
		with patch("jarvis._redis_lock.frappe.cache", return_value=fake_cache):
			with self.assertRaises(_ProtectedError):
				with su._fetch_lock("s1", "workspace") as acquired:
					self.assertTrue(acquired)
					raise _ProtectedError("boom inside lock")
		self.assertEqual(events, ["acquire", "release"])

	def test_fetch_lock_handles_lock_expiration_on_release(self):
		class _ExpiredLock:
			def acquire(self, blocking=False):
				return True

			def release(self):
				raise RuntimeError("Cannot release an unlocked lock")

		fake_cache = SimpleNamespace(lock=lambda *a, **kw: _ExpiredLock())
		with patch("jarvis._redis_lock.frappe.cache", return_value=fake_cache):
			with su._fetch_lock("s1", "workspace") as acquired:
				self.assertTrue(acquired)

	def test_preserves_valid_weekly_window_when_five_hour_expires_and_refresh_fails(self):
		payload = {
			"providers": [
				{
					"provider": "anthropic",
					"plan": "Max",
					"windows": {
						"five_hour": {"used_pct": 60.0, "resets_at": "2026-12-20T10:00:00Z"},
						"weekly": {"used_pct": 25.0, "resets_at": "2026-12-25T00:00:00Z"},
					},
				}
			]
		}
		set_ttls = []
		orig_set = self.mem.set_value

		def _track_set(key, val, expires_in_sec=None):
			if isinstance(val, dict) and val.get("ok"):
				set_ttls.append(expires_in_sec)
			return orig_set(key, val, expires_in_sec=expires_in_sec)

		self.mem.set_value = _track_set
		# Prime at 09:59:30Z (five_hour resets in 30s; weekly resets in 4+ days).
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760770.0),
			patch("jarvis.admin_client.post_subscription_usage", return_value=payload),
		):
			res1 = su.get_plan_usage()
		self.assertEqual(set(res1["providers"][0]["windows"]), {"five_hour", "weekly"})
		# Redis TTL must NOT collapse to 30s (the earliest reset) — it stays long enough for weekly.
		self.assertGreaterEqual(set_ttls[-1], 200)

		# At 10:00:30Z five_hour is expired; refresh fails -> weekly must be preserved and five_hour stripped.
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760830.0),
			patch("jarvis.admin_client.post_subscription_usage", side_effect=RuntimeError("blip")) as call,
		):
			res2 = su.get_plan_usage()
		call.assert_called_once()
		self.assertEqual(len(res2["providers"]), 1)
		self.assertNotIn("five_hour", res2["providers"][0]["windows"])
		self.assertEqual(res2["providers"][0]["windows"]["weekly"]["used_pct"], 25.0)

		# Immediate subsequent read within FAILED_TTL_S uses cooldown instead of looping upstream.
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760840.0),
			patch("jarvis.admin_client.post_subscription_usage") as call2,
		):
			res3 = su.get_plan_usage()
		call2.assert_not_called()
		self.assertEqual(res3["providers"][0]["windows"]["weekly"]["used_pct"], 25.0)

	def test_preserves_valid_five_hour_window_when_weekly_expires_and_refresh_fails(self):
		payload = {
			"providers": [
				{
					"provider": "anthropic",
					"plan": "Max",
					"windows": {
						"five_hour": {"used_pct": 14.0, "resets_at": "2026-12-20T14:00:00Z"},
						"weekly": {"used_pct": 88.0, "resets_at": "2026-12-20T10:00:00Z"},
					},
				}
			]
		}
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760770.0),
			patch("jarvis.admin_client.post_subscription_usage", return_value=payload),
		):
			su.get_plan_usage()

		# Weekly expired at 10:00Z; five_hour is still valid. Refresh returns empty/partial.
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760830.0),
			patch("jarvis.admin_client.post_subscription_usage", return_value={"providers": []}),
		):
			res = su.get_plan_usage()
		self.assertEqual(len(res["providers"]), 1)
		self.assertNotIn("weekly", res["providers"][0]["windows"])
		self.assertEqual(res["providers"][0]["windows"]["five_hour"]["used_pct"], 14.0)

	def test_max_freshness_period_triggers_refresh_even_when_reset_is_far_future(self):
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760000.0),
			patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD),
		):
			res1 = su.get_plan_usage()
		self.assertEqual(res1["providers"][0]["windows"]["five_hour"]["used_pct"], 42.0)

		updated = {
			"providers": [
				{
					"provider": "anthropic",
					"plan": "Max",
					"windows": {
						"five_hour": {"used_pct": 55.0, "resets_at": "2099-12-18T15:10:00Z"},
						"weekly": {"used_pct": 21.0, "resets_at": "2099-12-21T00:00:00Z"},
					},
				}
			]
		}
		# Past MAX_FRESHNESS_S (300s), even with 2099 resets_at, cache must refresh.
		with (
			patch(
				"jarvis.chat.subscription_usage.time.time",
				return_value=1797760000.0 + su.MAX_FRESHNESS_S + 5,
			),
			patch("jarvis.admin_client.post_subscription_usage", return_value=updated) as call,
		):
			res2 = su.get_plan_usage()
		call.assert_called_once()
		self.assertEqual(res2["providers"][0]["windows"]["five_hour"]["used_pct"], 55.0)

	def test_repeatedly_expired_upstream_windows_do_not_loop_and_replaced_account_never_inherits_siblings(
		self,
	):
		expired_payload = {
			"providers": [
				{
					"provider": "anthropic",
					"plan": "Max",
					"windows": {"five_hour": {"used_pct": 99.0, "resets_at": "2020-01-01T00:00:00Z"}},
				}
			]
		}
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760000.0),
			patch("jarvis.admin_client.post_subscription_usage", return_value=expired_payload) as call,
		):
			res1 = su.get_plan_usage()
		self.assertEqual(res1, {"providers": []})
		call.assert_called_once()

		# Second call within FAILED_TTL_S must hit negative cache, not loop upstream.
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760010.0),
			patch("jarvis.admin_client.post_subscription_usage", return_value=expired_payload) as call2,
		):
			res2 = su.get_plan_usage()
		call2.assert_not_called()
		self.assertEqual(res2, {"providers": []})

		# Now prime valid windows on account A, replace with account B mid-refresh, and fail refresh:
		# account B must NEVER inherit account A's sibling windows.
		self.settings = _settings_doc(models=[_sub_model_row(account_ref="SUB_A", oauth_blob="tok-a")])
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760500.0),
			patch("jarvis.admin_client.post_subscription_usage", return_value=GOOD),
		):
			self.assertEqual(len(su.get_plan_usage()["providers"]), 1)

		self.settings = _settings_doc(models=[_sub_model_row(account_ref="SUB_B", oauth_blob="tok-b")])
		with (
			patch("jarvis.chat.subscription_usage.time.time", return_value=1797760510.0),
			patch("jarvis.admin_client.post_subscription_usage", side_effect=RuntimeError("fail")),
		):
			res_b = su.get_plan_usage()
		self.assertEqual(res_b, {"providers": []})

	def test_extended_windows_remaining_capacity_precision_and_multi_account(self):
		# Two configured Claude accounts; upstream returns single anonymous row -> active_account scope.
		self.settings = _settings_doc(
			models=[
				_sub_model_row(
					accounts=[
						{
							"upstream": "anthropic",
							"account_ref": "SUB_1",
							"label": "Acct 1",
							"oauth_blob": "t1",
						},
						{
							"upstream": "anthropic",
							"account_ref": "SUB_2",
							"label": "Acct 2",
							"oauth_blob": "t2",
						},
					]
				)
			]
		)
		ext_payload = {
			"providers": [
				{
					"provider": "anthropic",
					"plan": "Max",
					"windows": {
						"five_hour": {"used_pct": 99.6, "resets_at": "2099-12-20T15:00:00Z"},
						"weekly": {"used_pct": 18.2, "resets_at": "2099-12-25T00:00:00Z"},
						"seven_day_sonnet": {"used_pct": 0.0, "resets_at": "2099-12-25T00:00:00Z"},
					},
				}
			]
		}
		with patch("jarvis.admin_client.post_subscription_usage", return_value=ext_payload):
			res = su.get_plan_usage()

		row = res["providers"][0]
		self.assertEqual(row["accountScope"], "active_account")
		self.assertEqual(row["accountCountConfigured"], 2)
		self.assertEqual(row["windows"]["five_hour"]["remaining_pct"], 0.4)
		self.assertEqual(row["windows"]["weekly"]["remaining_pct"], 81.8)
		self.assertEqual(row["windows"]["seven_day_sonnet"]["remaining_pct"], 100.0)
		norm_by_id = {w["id"]: w for w in row["normalizedWindows"]}
		self.assertEqual(norm_by_id["five_hour"]["usedPercent"], 99.6)
		self.assertEqual(norm_by_id["five_hour"]["remainingPercent"], 0.4)
		self.assertEqual(norm_by_id["seven_day_sonnet"]["model"], "sonnet")

		# Multi-account upstream response with distinct account_id preserves both accounts.
		su.invalidate_plan_usage_cache()
		multi_payload = {
			"providers": [
				{
					"provider": "anthropic",
					"account_id": "acct-1",
					"account_label": "Workspace account 1",
					"plan": "Max",
					"windows": {"weekly": {"used_pct": 18.0, "resets_at": "2099-12-25T00:00:00Z"}},
				},
				{
					"provider": "anthropic",
					"account_id": "acct-2",
					"account_label": "Workspace account 2",
					"plan": "Pro",
					"windows": {"weekly": {"used_pct": 65.0, "resets_at": "2099-12-25T00:00:00Z"}},
				},
			]
		}
		with patch("jarvis.admin_client.post_subscription_usage", return_value=multi_payload):
			res_multi = su.get_plan_usage()
		self.assertEqual(len(res_multi["providers"]), 2)
		self.assertEqual(
			[r["accountLabel"] for r in res_multi["providers"]],
			["Workspace account 1", "Workspace account 2"],
		)
		self.assertEqual(
			[r["windows"]["weekly"]["remaining_pct"] for r in res_multi["providers"]], [82.0, 35.0]
		)

	def test_multi_account_subscription_response_uses_cache_and_preserves_siblings(self):
		self.settings = _settings_doc(
			models=[
				_sub_model_row(
					accounts=[
						{
							"upstream": "anthropic",
							"account_ref": "SUB_1",
							"label": "Acct 1",
							"oauth_blob": "t1",
						},
						{
							"upstream": "anthropic",
							"account_ref": "SUB_2",
							"label": "Acct 2",
							"oauth_blob": "t2",
						},
					]
				)
			]
		)
		clock = {"t": 1700000000.0}
		five_hr_reset = su._iso_utc(clock["t"] + 60.0)
		weekly_reset = su._iso_utc(clock["t"] + 86400.0)
		multi_payload = {
			"providers": [
				{
					"provider": "anthropic",
					"account_id": "acct-1",
					"account_label": "Workspace account 1",
					"plan": "Max",
					"windows": {
						"five_hour": {"used_pct": 25.0, "resets_at": five_hr_reset},
						"weekly": {"used_pct": 18.0, "resets_at": weekly_reset},
					},
				},
				{
					"provider": "anthropic",
					"account_id": "acct-2",
					"account_label": "Workspace account 2",
					"plan": "Pro",
					"windows": {
						"weekly": {"used_pct": 65.0, "resets_at": weekly_reset},
					},
				},
			]
		}
		with (
			patch.object(su.time, "time", side_effect=lambda: clock["t"]),
			patch("jarvis.admin_client.post_subscription_usage", return_value=multi_payload) as call1,
		):
			r1 = su.get_plan_usage()
			# Immediate second call must hit cache -> zero additional upstream calls.
			clock["t"] += 15.0
			r2 = su.get_plan_usage()

		call1.assert_called_once()
		self.assertEqual(len(r1["providers"]), 2)
		self.assertEqual(len(r2["providers"]), 2)

		# Advance past five_hour reset on acct-1 while weekly remains valid on both accounts;
		# if upstream fails, both accounts still preserve their valid weekly windows without looping.
		clock["t"] += 60.0
		with (
			patch.object(su.time, "time", side_effect=lambda: clock["t"]),
			patch(
				"jarvis.admin_client.post_subscription_usage", side_effect=RuntimeError("down")
			) as fail_call,
		):
			r3 = su.get_plan_usage()
			r4 = su.get_plan_usage()

		fail_call.assert_called_once()
		self.assertEqual(len(r3["providers"]), 2)
		by_id = {r["accountId"]: r for r in r3["providers"]}
		self.assertNotIn("five_hour", by_id["acct-1"]["windows"])
		self.assertEqual(by_id["acct-1"]["windows"]["weekly"]["remaining_pct"], 82.0)
		self.assertEqual(by_id["acct-2"]["windows"]["weekly"]["remaining_pct"], 35.0)
		self.assertEqual(len(r4["providers"]), 2)
		self.assertEqual(r4["cacheTtlSeconds"], su.CACHE_TTL_S)
		self.assertTrue(all(p.get("freshUntil") for p in r4["providers"]))
