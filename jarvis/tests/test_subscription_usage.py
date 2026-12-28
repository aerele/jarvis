"""Plan limits on Settings -> Usage (jarvis.chat.subscription_usage) and the cache they
share with API credit (jarvis.chat.usage_limits_cache). Only the admin's HTTP answer and the
settings are fake; the cache is the site's own."""

import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import api as chat_api
from jarvis.chat import subscription_usage as su
from jarvis.chat import usage_limits_cache as cache

JOB = "jarvis.chat.subscription_usage.refresh_plan_usage"
POST = "jarvis.admin_client.post_subscription_usage"


def iso(seconds_ahead: float) -> str:
	return (datetime.now(timezone.utc) + timedelta(seconds=seconds_ahead)).isoformat()


def provider_row(provider="anthropic", plan="Max", five_hour=42, weekly=18, five_in=7200, week_in=300000):
	return {
		"provider": provider,
		"plan": plan,
		"windows": {
			"five_hour": {"used_pct": five_hour, "resets_at": iso(five_in)},
			"weekly": {"used_pct": weekly, "resets_at": iso(week_in)},
		},
	}


def answer(*rows) -> dict:
	return {"providers": list(rows)}


class EncryptedRow(SimpleNamespace):
	"""A models[] row. Reading its encrypted field is counted."""

	def get_password(self, field, raise_exception=False):
		self.decrypted.append(field)
		return self.accounts_json


def model(*upstreams, enabled=1, credential_type="subscription", refs=None):
	accounts = [
		{"upstream": u, "account_ref": (refs or {}).get(i, f"SUB_{i}"), "oauth_blob": "sk-ant-secret"}
		for i, u in enumerate(upstreams)
	]
	return EncryptedRow(
		enabled=enabled,
		credential_type=credential_type,
		provider="anthropic",
		model="m",
		subscription_accounts="***",
		accounts_json=json.dumps(accounts),
		decrypted=[],
	)


def settings_doc(*models, modified="1", **values):
	doc = SimpleNamespace(
		modified=modified,
		llm_auth_mode="api_key",
		llm_provider="",
		llm_oauth_connected_at=None,
		llm_pool_synced_at=None,
		llm_direct_synced_at=None,
		last_sync_status="",
	)
	doc.__dict__.update(values)
	doc.get = lambda key, default=None: list(models) if key == "models" else default
	return doc


class PlanLimitsCase(FrappeTestCase):
	def setUp(self):
		cache._new_generation()
		self.connect(model("anthropic"))
		get_doc = frappe.get_cached_doc
		fake = lambda *a, **kw: self.settings if a == ("Jarvis Settings",) else get_doc(*a, **kw)  # noqa: E731
		for p in (
			patch("frappe.get_cached_doc", side_effect=fake),
			patch.object(su, "has_jarvis_admin_access", return_value=True),
			patch("frappe.log_error"),
		):
			started = p.start()
			self.addCleanup(p.stop)
		self.log_error = started
		enqueue = patch("frappe.enqueue")
		self.enqueue = enqueue.start()
		self.addCleanup(enqueue.stop)
		frappe.cache.delete_value("jarvis:plan-limits:failure-logged")

	def connect(self, *models, **values):
		self.settings = settings_doc(*models, **values)

	def job(self, result):
		"""Run the background job with ``result`` as the admin's answer."""
		effect = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
		with patch(POST, **effect) as call:
			su.refresh_plan_usage()
		return call

	def read(self, **kw) -> dict:
		"""``{provider: {window: used_pct}}`` as the page gets it."""
		self.out = su.read_plan_usage("admin@example.test", **kw)
		return {
			p["provider"]: {k: w["used_pct"] for k, w in p["windows"].items()} for p in self.out["providers"]
		}

	def later(self, seconds: float):
		return patch.object(time, "time", return_value=time.time() + seconds)


class TestReadPlanUsage(PlanLimitsCase):
	def test_members_get_nothing_about_the_plan(self):
		self.job(answer(provider_row()))
		with patch.object(su, "has_jarvis_admin_access", return_value=False):
			self.assertEqual(self.read(retry=True), {})
		self.assertFalse(self.out["authorized"])
		self.assertFalse(self.out["refreshing"])
		self.enqueue.assert_not_called()

	def test_a_saved_sign_in_that_cannot_be_read_is_a_failed_reading(self):
		row = model("anthropic")
		row.accounts_json = json.dumps(["not a dict"])
		self.connect(row)
		self.job(answer(provider_row())).assert_not_called()
		self.assertEqual(self.read(), {})
		self.assertFalse(self.out["refreshing"])
		self.log_error.assert_called_once()
		with self.later(cache.RETRY_GAP_S + 1):
			self.read(retry=True)
			self.assertTrue(self.out["refreshing"])

	def test_page_opens_never_decrypt_or_call_anyone(self):
		with patch(POST) as call:
			self.assertEqual(self.read(), {})
			self.assertTrue(self.out["refreshing"])
			call.assert_not_called()
		self.job(answer(provider_row()))
		row = self.settings.get("models")[0]
		row.decrypted.clear()
		self.assertEqual(self.read(), {"anthropic": {"five_hour": 42.0, "weekly": 18.0}})
		self.assertFalse(self.out["refreshing"])
		self.assertEqual(row.decrypted, [])
		self.assertNotIn("sk-ant-secret", json.dumps(self.out))

	def test_a_missing_reading_queues_one_job_per_connection(self):
		self.read()
		self.read()
		first, second = (c.kwargs["job_id"] for c in self.enqueue.call_args_list)
		self.assertEqual(self.enqueue.call_args.args, (JOB,))
		self.assertTrue(self.enqueue.call_args.kwargs["deduplicate"])
		self.assertEqual(first, second)
		self.connect(model("anthropic"), modified="2")
		self.read()
		self.assertNotEqual(self.enqueue.call_args.kwargs["job_id"], first)

	def test_without_a_subscription_nothing_is_queued(self):
		for doc in (
			settings_doc(),
			settings_doc(model(credential_type="api_key")),
			settings_doc(model("anthropic", enabled=0)),
			settings_doc(llm_auth_mode="oauth", llm_provider="anthropic"),
		):
			self.settings = doc
			self.assertEqual(self.read(), {})
			self.assertFalse(self.out["refreshing"])
		self.enqueue.assert_not_called()

	def test_the_older_single_sign_in_counts(self):
		self.connect(llm_auth_mode="oauth", llm_provider="OpenAI", llm_oauth_connected_at="2026-12-01")
		self.job(answer(provider_row("openai")))
		self.assertEqual(list(self.read()), ["openai"])

	def test_only_signed_in_providers_and_how_many_accounts_each_has(self):
		self.connect(model("anthropic", "anthropic"), model("anthropic", refs={0: "SUB_0"}))
		self.job(answer(provider_row(), provider_row("openai")))
		self.assertEqual(list(self.read()), ["anthropic"])
		self.assertEqual(self.out["providers"][0]["accountCountConfigured"], 2)
		self.assertEqual(self.out["providers"][0]["plan"], "Max")

	def test_reads_again_after_five_minutes(self):
		self.job(answer(provider_row()))
		with self.later(su.CACHE_TTL_S + 1):
			self.assertEqual(self.read(), {})
			self.assertTrue(self.out["refreshing"])

	def test_a_window_that_reset_is_hidden_and_read_again(self):
		self.job(answer(provider_row(five_in=60)))
		with self.later(61):
			self.assertEqual(self.read(), {"anthropic": {"weekly": 18.0}})
			self.assertTrue(self.out["refreshing"])

	def test_a_window_already_reset_does_not_repeat_the_read_at_once(self):
		self.job(answer(provider_row(five_in=-5)))
		self.assertEqual(self.read(), {"anthropic": {"weekly": 18.0}})
		self.assertFalse(self.out["refreshing"])

	def test_a_plan_with_one_window_only_is_a_full_answer(self):
		row = provider_row()
		del row["windows"]["five_hour"]
		self.job(answer(row))
		with self.later(su.FAILED_TTL_S + 1):
			self.assertEqual(self.read(), {"anthropic": {"weekly": 18.0}})
			self.assertFalse(self.out["refreshing"])


class TestFailedPlanUsage(PlanLimitsCase):
	def test_a_failure_waits_and_is_logged_once(self):
		for _ in range(2):
			self.job(RuntimeError("down"))
		self.log_error.assert_called_once()
		self.assertEqual(self.read(), {})
		self.assertFalse(self.out["refreshing"])
		with self.later(su.FAILED_TTL_S + 1):
			self.read()
			self.assertTrue(self.out["refreshing"])

	def test_the_users_retry_does_not_wait_but_cannot_hammer(self):
		self.job(RuntimeError("down"))
		self.read(retry=True)
		self.assertFalse(self.out["refreshing"])
		with self.later(cache.RETRY_GAP_S + 1):
			self.read()
			self.assertFalse(self.out["refreshing"])
			self.read(retry=True)
			self.assertTrue(self.out["refreshing"])
			# The page asks again without ``retry`` while the job runs.
			self.read()
			self.assertTrue(self.out["refreshing"])
			self.job(RuntimeError("still down"))
			self.read()
			self.assertFalse(self.out["refreshing"])

	def test_retry_does_nothing_after_a_good_read(self):
		self.job(answer(provider_row()))
		with self.later(cache.RETRY_GAP_S + 1):
			self.read(retry=True)
		self.assertFalse(self.out["refreshing"])

	def test_one_failed_provider_keeps_its_last_good_windows(self):
		self.connect(model("anthropic", "openai"))
		self.job(answer(provider_row(), provider_row("openai", five_hour=7, five_in=60)))
		with self.later(61):
			self.job(answer(provider_row(five_hour=50)))
			self.assertEqual(
				self.read(), {"anthropic": {"five_hour": 50.0, "weekly": 18.0}, "openai": {"weekly": 18.0}}
			)
		with self.later(su.CACHE_TTL_S + 1):
			self.assertNotIn("openai", self.read())

	def test_a_cache_outage_shows_nothing_and_raises_nothing(self):
		with (
			patch.object(frappe.cache, "get_value", side_effect=ConnectionError),
			patch.object(frappe.cache, "set_value", side_effect=ConnectionError),
		):
			self.job(answer(provider_row()))
			self.assertEqual(self.read(), {})


class TestConnectionChanges(PlanLimitsCase):
	def test_any_change_of_the_connection_hides_the_old_limits(self):
		changes = (
			{"modified": "2"},
			{"llm_pool_synced_at": "2026-12-28 10:00:00"},
			{"llm_direct_synced_at": "2026-12-28 10:00:00"},
			{"last_sync_status": "ok"},
		)
		for change in changes:
			self.connect(model("anthropic"))
			self.job(answer(provider_row()))
			self.assertEqual(list(self.read()), ["anthropic"])
			self.connect(model("anthropic"), **change)
			self.assertEqual(self.read(), {}, change)

	def test_a_sign_in_change_hides_the_old_limits_now_and_after_the_commit(self):
		self.job(answer(provider_row()))
		with patch.object(frappe.db, "after_commit") as after_commit:
			cache.invalidate_usage_limits()
		self.assertEqual(self.read(), {})
		# A job that ran before the commit still saw the old sign-in.
		self.job(answer(provider_row()))
		after_commit.add.call_args.args[0]()
		self.assertEqual(self.read(), {})

	def test_an_answer_that_arrives_after_a_change_is_never_shown(self):
		def changed_meanwhile():
			cache._new_generation()
			return answer(provider_row())

		with patch(POST, side_effect=changed_meanwhile):
			su.refresh_plan_usage()
		self.assertEqual(self.read(), {})


class TestAdminAnswer(PlanLimitsCase):
	def test_the_real_response_from_the_admin(self):
		"""Admin #1100's envelope over HTTP, with the fleet agent's ``checked_at`` left in."""
		data = {**answer(provider_row(five_hour=42.04)), "checked_at": 1766070000}
		response = Mock(
			status_code=200, ok=True, headers={}, text=json.dumps({"message": {"ok": True, "data": data}})
		)
		response.json.return_value = {"message": {"ok": True, "data": data}}
		with (
			patch("jarvis.admin_client._admin_url", return_value="https://admin.example.test"),
			patch("jarvis.admin_client._admin_access_token", return_value="token"),
			patch("jarvis.admin_client.site_pin.assert_not_copy"),
			patch("requests.post", return_value=response) as post,
		):
			su.refresh_plan_usage()
		self.assertTrue(post.call_args.args[0].endswith("api.tenant.subscription_usage"))
		self.assertEqual(self.read(), {"anthropic": {"five_hour": 42.0, "weekly": 18.0}})
		row = self.out["providers"][0]
		self.assertEqual(set(row), {"provider", "plan", "windows", "accountCountConfigured", "updatedAt"})
		self.assertEqual(row["windows"]["five_hour"]["remaining_pct"], 58.0)
		self.assertNotIn("checked_at", json.dumps(self.out))

	def test_anything_malformed_is_dropped(self):
		for payload in (None, [], "x", {}, {"providers": "x"}, {"providers": [None, {"provider": "other"}]}):
			self.assertEqual(su._clean(payload), {})
		for used in (None, True, "42", float("nan"), float("inf")):
			row = {"provider": "openai", "windows": {"weekly": {"used_pct": used}}}
			self.assertEqual(su._clean(answer(row)), {})
		windows = {
			"five_hour": {"used_pct": 140, "resets_at": "soon"},
			"weekly": {"used_pct": -3, "resets_at": 12},
			"monthly": {"used_pct": 5},
		}
		row = su._clean(answer({"provider": "openai", "plan": 7, "windows": windows}))["openai"]
		self.assertIsNone(row["plan"])
		self.assertEqual(
			row["windows"],
			{
				"five_hour": {"used_pct": 100.0, "resets_at": None},
				"weekly": {"used_pct": 0.0, "resets_at": None},
			},
		)


class TestPlanUsageAccess(FrappeTestCase):
	def test_a_user_without_a_jarvis_role_is_refused(self):
		email = "no-jarvis-role@example.test"
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": "No role", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		self.addCleanup(frappe.set_user, frappe.session.user)
		for user in (email, "Guest"):
			frappe.set_user(user)
			with patch.object(su, "read_plan_usage") as read, self.assertRaises(frappe.PermissionError):
				chat_api.get_subscription_usage()
			read.assert_not_called()
