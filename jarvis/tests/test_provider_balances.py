"""API credit and key spending limits on Settings -> Usage (jarvis.chat.provider_balances).
Only the providers' HTTP answers and the settings are fake; the cache is the site's own."""

import json
import time
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import api as chat_api
from jarvis.chat import provider_balances as pb
from jarvis.chat import provider_capabilities as pc
from jarvis.chat import usage_limits_cache as cache

KEY = "https://openrouter.ai/api/v1/key"
CREDITS = "https://openrouter.ai/api/v1/credits"
DEEPSEEK = "https://api.deepseek.com/user/balance"
KIMI = "https://api.moonshot.ai/v1/users/me/balance"
KIMI_CN = "https://api.moonshot.cn/v1/users/me/balance"


class Encrypted(SimpleNamespace):
	"""A document with encrypted fields. Every read of one is counted."""

	def get_password(self, field, raise_exception=False):
		self.decrypted.append(field)
		return self.secret


def model(provider="deepseek", secret="sk-one", name="m", base_url="", enabled=1, credential_type="api_key"):
	return Encrypted(
		provider=provider,
		secret=secret,
		api_key="***",
		model=name,
		base_url=base_url,
		enabled=enabled,
		credential_type=credential_type,
		decrypted=[],
	)


def settings_doc(*models, modified="1", secret="", **values):
	doc = Encrypted(
		modified=modified,
		secret=secret,
		decrypted=[],
		llm_auth_mode="api_key",
		llm_provider="",
		llm_model="",
		llm_base_url="",
		llm_api_key="***" if secret else "",
	)
	doc.__dict__.update(values)
	doc.get = lambda key, default=None: list(models) if key == "models" else doc.__dict__.get(key, default)
	return doc


def deepseek(total="12.50", currency="USD", **more) -> dict:
	return {"balance_infos": [{"currency": currency, "total_balance": total, **more}]}


def kimi(available, **more) -> dict:
	return {"code": 0, "data": {"available_balance": available, **more}}


class TestProviderCapabilities(FrappeTestCase):
	def test_aliases_and_unknown_providers(self):
		aliases = {
			"claude": "anthropic",
			"codex": "openai",
			"gemini": "google",
			"antigravity": "google",
			"grok": "xai",
			"kimi": "moonshot",
			"zai_coding": "zai",
			"vertex_ai": "google_vertex",
			"bedrock": "aws_bedrock",
			"deepseek_api": "deepseek",
		}
		self.assertEqual({a: pc.canonical_provider(a) for a in aliases}, aliases)
		self.assertFalse(pc.get_provider_capability("my_future_provider").supports_api_balance)

	def test_every_provider_with_a_balance_can_be_read(self):
		able = {p for p, c in pc._CAPABILITIES.items() if c.supports_api_balance or c.supports_key_limit}
		self.assertEqual(able, set(pb.ENDPOINTS))


class CreditCase(FrappeTestCase):
	def setUp(self):
		cache._new_generation()
		self.settings = settings_doc(model())
		self.web: dict = {}
		self.asked: list[tuple[str, str]] = []
		get_doc = frappe.get_cached_doc
		fake = lambda *a, **kw: self.settings if a == ("Jarvis Settings",) else get_doc(*a, **kw)  # noqa: E731
		frappe.cache.delete_value("jarvis:api-credit:failure-logged")
		for p in (
			patch("frappe.get_cached_doc", side_effect=fake),
			patch.object(pb, "has_jarvis_admin_access", return_value=True),
			patch.object(pb.link_fetch, "request_pinned", side_effect=self._answer),
		):
			p.start()
			self.addCleanup(p.stop)
		p = patch("frappe.enqueue")
		self.enqueue = p.start()
		self.addCleanup(p.stop)

	def _answer(self, url, *, headers, **kw):
		"""``self.web``: ``{url: body | (status, body) | (status, body, headers) | exception}``."""
		secret = headers["Authorization"].removeprefix("Bearer ")
		self.asked.append((url, secret))
		reply = self.web.get((url, secret), self.web.get(url))
		if isinstance(reply, Exception):
			raise reply
		status, body, extra = (*reply, {})[:3] if isinstance(reply, tuple) else (200, reply, {})
		return status, extra, json.dumps(body).encode()

	def read(self, **kw) -> list[dict]:
		self.out = pb.read_provider_balances("admin@example.test", **kw)
		return self.out["providers"]

	def fetch(self) -> list[dict]:
		"""Run the background job, then read what the page gets."""
		self.asked.clear()
		pb.refresh_provider_balances()
		return self.read()

	def later(self, seconds: float):
		return patch.object(time, "time", return_value=time.time() + seconds)


class TestReadBalances(CreditCase):
	def test_page_opens_never_decrypt_or_call_a_provider(self):
		self.assertEqual(self.read(), [])
		self.assertTrue(self.out["refreshing"])
		self.assertTrue(self.out["hasBalanceProviders"])
		self.enqueue.assert_called_once()
		self.assertEqual(self.enqueue.call_args.args, (f"{pb.__name__}.refresh_provider_balances",))
		self.web[DEEPSEEK] = deepseek()
		self.fetch()
		self.asked.clear()
		row = self.settings.get("models")[0]
		row.decrypted.clear()
		self.assertEqual(self.read()[0]["balance"]["remaining"], 12.5)
		self.assertFalse(self.out["refreshing"])
		self.assertEqual((self.asked, row.decrypted), ([], []))

	def test_members_get_nothing_and_queue_nothing(self):
		self.web[DEEPSEEK] = deepseek()
		self.fetch()
		with patch.object(pb, "has_jarvis_admin_access", return_value=False):
			self.assertEqual(self.read(), [])
		self.assertFalse(self.out["authorized"])
		self.enqueue.assert_not_called()

	def test_guests_are_refused(self):
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			chat_api.get_provider_balances()

	def test_without_a_readable_key_nothing_is_queued(self):
		for doc in (
			settings_doc(),
			settings_doc(model("openai")),
			settings_doc(model(enabled=0)),
			settings_doc(model("moonshot", credential_type="subscription")),
			settings_doc(llm_auth_mode="oauth", llm_provider="deepseek"),
		):
			self.settings = doc
			self.assertEqual(self.read(), [])
			self.assertFalse(self.out["hasBalanceProviders"])
		self.enqueue.assert_not_called()

	def test_old_amounts_stay_while_newer_ones_are_read(self):
		self.web[DEEPSEEK] = deepseek()
		self.fetch()
		with self.later(pb.CACHE_TTL_S + 1):
			self.assertEqual(self.read()[0]["balance"]["remaining"], 12.5)
			self.assertTrue(self.out["refreshing"])

	def test_a_changed_key_hides_the_old_amount(self):
		self.web[DEEPSEEK] = deepseek()
		self.fetch()
		self.settings = settings_doc(model(secret="sk-two"), modified="2")
		self.assertEqual(self.read(), [])

	def test_an_answer_that_arrives_after_a_change_is_never_shown(self):
		def changed_meanwhile(rows):
			cache._new_generation()
			return rows

		self.web[DEEPSEEK] = deepseek()
		with patch.object(pb, "_show_shared_credit_once", side_effect=changed_meanwhile) as changed:
			self.assertEqual(self.fetch(), [])
		changed.assert_called_once()

	def test_no_key_reaches_the_page_or_the_cache(self):
		self.web[DEEPSEEK] = deepseek()
		with patch.object(frappe.cache, "set_value", wraps=frappe.cache.set_value) as stored:
			self.fetch()
		self.assertNotIn("sk-one", repr(stored.call_args_list) + json.dumps(self.out))


class TestAccounts(CreditCase):
	def test_models_sharing_a_key_are_one_account(self):
		self.settings = settings_doc(model(name="a"), model(name="b"), model(name="a"))
		self.web[DEEPSEEK] = deepseek()
		(row,) = self.fetch()
		self.assertEqual(row["models"], ["a", "b"])
		self.assertEqual(row["accountLabel"], "Workspace account")
		self.assertEqual(self.asked, [(DEEPSEEK, "sk-one")])

	def test_two_keys_are_two_accounts(self):
		self.settings = settings_doc(model(), model(secret="sk-two"))
		self.web = {(DEEPSEEK, "sk-one"): deepseek("1"), (DEEPSEEK, "sk-two"): deepseek("2")}
		rows = self.fetch()
		self.assertEqual([r["balance"]["remaining"] for r in rows], [1.0, 2.0])
		self.assertEqual([r["accountLabel"] for r in rows], ["Workspace account 1", "Workspace account 2"])
		self.assertEqual(len({r["accountId"] for r in rows}), 2)

	def test_a_row_without_a_key_uses_the_one_stored_for_its_provider(self):
		self.settings = settings_doc(model(name="a"), model(name="b", secret=""))
		self.web[DEEPSEEK] = deepseek()
		self.assertEqual(self.fetch()[0]["models"], ["a", "b"])

	def test_the_older_single_connection(self):
		self.settings = settings_doc(llm_provider="deepseek", llm_model="x", secret="sk-old")
		self.web[DEEPSEEK] = deepseek("5")
		self.assertEqual(self.fetch()[0]["balance"]["remaining"], 5.0)
		self.assertEqual(self.asked, [(DEEPSEEK, "sk-old")])

	def test_a_key_is_never_sent_to_an_address_from_settings(self):
		self.settings = settings_doc(
			model("moonshot", "sk-cn", base_url="https://api.moonshot.cn/v1"),
			model("moonshot", "sk-evil", base_url="https://evil.example.test/v1"),
			model("deepseek", "sk-ds", base_url="https://evil.example.test"),
		)
		self.web = {
			KIMI_CN: kimi(0, voucher_balance=0, cash_balance=-1.25),
			KIMI: kimi(-0.5),
			DEEPSEEK: deepseek(),
		}
		rows = self.fetch()
		self.assertEqual(set(self.asked), {(KIMI_CN, "sk-cn"), (KIMI, "sk-evil"), (DEEPSEEK, "sk-ds")})
		self.assertEqual(
			[(r["balance"]["remaining"], r["balance"]["currency"]) for r in rows],
			[(0.0, "CNY"), (-0.5, "USD"), (12.5, "USD")],
		)
		self.assertEqual(rows[0]["balance"]["toppedUp"], -1.25)


class TestOpenRouter(CreditCase):
	def setUp(self):
		super().setUp()
		self.settings = settings_doc(model("openrouter"))
		self.web[CREDITS] = {"data": {"total_credits": 100.0, "total_usage": 87.55}}

	def key(self, **data) -> dict:
		cache._new_generation()
		self.web[KEY] = {"data": data}
		return self.fetch()[0]

	def test_credit_and_key_limit_are_separate_amounts(self):
		row = self.key(limit=100, limit_remaining=65, limit_reset="monthly", usage=120, usage_monthly=35)
		self.assertEqual(row["balance"], {"remaining": 12.45, "currency": "USD"})
		self.assertEqual(
			row["spendingLimit"],
			{
				"limit": 100.0,
				"used": 35.0,
				"remaining": 65.0,
				"currency": "USD",
				"period": "monthly",
				"unlimited": False,
			},
		)
		self.assertEqual((row["status"], row["retryable"]), ("available", False))

	def test_a_plain_key_may_not_read_the_credit(self):
		self.web[CREDITS] = (403, {"error": {"message": "Only management keys can perform this operation"}})
		row = self.key(limit=None, usage=4.25)
		self.assertTrue(row["spendingLimit"]["unlimited"])
		self.assertEqual(row["spendingLimit"]["used"], 4.25)
		self.assertIsNone(row["balance"])
		self.assertEqual((row["status"], row["balanceStatus"]), ("available", "not_authorized"))

	def test_a_missing_limit_is_not_unlimited(self):
		self.assertIsNone(self.key(label="x")["spendingLimit"])
		self.assertFalse(self.key(usage=3)["spendingLimit"]["unlimited"])
		self.assertFalse(self.key(limit="junk", usage=3)["spendingLimit"]["unlimited"])

	def test_lifetime_spend_never_stands_in_for_a_window(self):
		row = self.key(limit=50, limit_reset="monthly", usage=900)
		self.assertIsNone(row["spendingLimit"]["used"])
		self.assertIsNone(row["spendingLimit"]["remaining"])
		self.assertIsNone(self.key(limit=50, limit_reset="yearly", usage=900)["spendingLimit"]["period"])

	def test_a_rejected_key(self):
		self.web = {KEY: (401, {}), CREDITS: (401, {})}
		(row,) = self.fetch()
		self.assertEqual((row["status"], row["retryable"]), ("not_authorized", False))

	def test_keys_of_one_organization_show_its_credit_once(self):
		self.settings = settings_doc(*(model("openrouter", f"sk-{i}") for i in range(4)))
		for i, org in enumerate(("org-a", "org-a", "org-b", None)):
			self.web[(KEY, f"sk-{i}")] = {
				"data": {"limit": 10 + i, "usage": 0, "organization_id": org, "creator_user_id": "same"}
			}
		rows = self.fetch()
		self.assertEqual([bool(r["balance"]) for r in rows], [True, False, True, True])
		self.assertEqual([r.get("balanceDeduplicated", False) for r in rows], [False, True, False, False])
		self.assertEqual([r["spendingLimit"]["limit"] for r in rows], [10.0, 11.0, 12.0, 13.0])
		self.assertNotIn("org-a", json.dumps(self.out))

	def test_a_wait_on_one_endpoint_does_not_hold_the_other(self):
		self.web[CREDITS] = (429, {}, {"Retry-After": "600"})
		row = self.key(limit=50, usage=10)
		self.assertEqual((row["status"], row["balanceStatus"]), ("partial", "rate_limited"))
		self.assertEqual(row["retryAfterSeconds"], 600)
		with self.later(pb.CACHE_TTL_S + 1):
			self.fetch()
			self.assertEqual([url for url, _ in self.asked], [KEY])
		with self.later(601):
			self.fetch()
			self.assertEqual({url for url, _ in self.asked}, {KEY, CREDITS})


class TestDeepSeekAndKimi(CreditCase):
	def test_deepseek_currencies_stay_apart(self):
		self.web[DEEPSEEK] = {
			"balance_infos": [
				{
					"currency": "CNY",
					"total_balance": "110.00",
					"granted_balance": "10",
					"topped_up_balance": "100",
				},
				{"currency": "USD", "total_balance": "2.50"},
				{"currency": "XXX", "total_balance": "9"},
				{"currency": "USD", "total_balance": True},
			]
		}
		(row,) = self.fetch()
		self.assertEqual(row["balance"]["remaining"], 2.5)
		self.assertEqual(
			[(b["currency"], b["remaining"]) for b in row["balances"]], [("USD", 2.5), ("CNY", 110.0)]
		)
		self.assertEqual((row["balances"][1]["granted"], row["balances"][1]["toppedUp"]), (10.0, 100.0))

	def test_answers_without_a_usable_amount(self):
		self.settings = settings_doc(model(), model("moonshot"))
		for ds, km in (
			({}, {}),
			(deepseek("NaN"), kimi("Infinity")),
			({"balance_infos": "x"}, {"code": 0, "data": []}),
			(deepseek(None), {"code": 5, "data": {"available_balance": 3}}),
			([], "text"),
		):
			cache._new_generation()
			self.web = {DEEPSEEK: ds, KIMI: km}
			for row in self.fetch():
				self.assertIsNone(row["balance"], row)
				self.assertIn(row["status"], ("unavailable", "temporarily_unavailable"))


class TestFailures(CreditCase):
	def test_one_provider_failing_leaves_the_others(self):
		self.settings = settings_doc(model(), model("moonshot"), model("openrouter"))
		self.web = {
			DEEPSEEK: (429, {}, {"retry-after": "45"}),
			KIMI: ConnectionError("timeout"),
			KEY: {"data": {"limit": 50, "limit_remaining": 40, "usage": 10}},
			CREDITS: (500, {}),
		}
		rows = {r["provider"]: r for r in self.fetch()}
		self.assertEqual(
			{p: (r["status"], r["retryAfterSeconds"]) for p, r in rows.items()},
			{
				"deepseek": ("rate_limited", 45),
				"moonshot": ("temporarily_unavailable", pb.FAILED_TTL_S),
				"openrouter": ("partial", pb.FAILED_TTL_S),
			},
		)
		self.assertEqual(rows["openrouter"]["spendingLimit"]["remaining"], 40.0)

	def test_the_users_retry_asks_only_what_failed(self):
		self.settings = settings_doc(model(), model("moonshot"))
		self.web = {DEEPSEEK: (500, {}), KIMI: (429, {}, {"Retry-After": "900"})}
		self.fetch()
		with self.later(cache.RETRY_GAP_S + 1):
			self.read()
			self.assertFalse(self.out["refreshing"])
			self.read(retry=True)
			self.assertTrue(self.out["refreshing"])
			self.web[DEEPSEEK] = deepseek()
			self.assertEqual(self.fetch()[0]["status"], "available")
		self.assertEqual([url for url, _ in self.asked], [DEEPSEEK])

	def test_retry_also_asks_a_provider_that_gave_no_amount(self):
		self.web[DEEPSEEK] = {"balance_infos": []}
		self.assertEqual(self.fetch()[0]["status"], "unavailable")
		with self.later(cache.RETRY_GAP_S + 1):
			self.read(retry=True)
			self.assertTrue(self.out["refreshing"])
			self.web[DEEPSEEK] = deepseek()
			self.assertEqual(self.fetch()[0]["status"], "available")

	def test_a_crash_of_the_first_job_still_shows_an_error(self):
		with patch.object(pb, "_row", side_effect=RuntimeError("bug")), patch("frappe.log_error"):
			self.web[DEEPSEEK] = deepseek()
			self.assertEqual(self.fetch(), [])
		self.assertTrue(self.out["hasBalanceProviders"])
		self.assertFalse(self.out["refreshing"])

	def test_retry_after_stays_within_limits(self):
		now = 1_800_000_000
		for text, seconds in (
			("30", 30),
			("0", 5),
			("-1", 5),
			("99999", 3600),
			("inf", 3600),
			("nan", pb.FAILED_TTL_S),
			("soon", pb.FAILED_TTL_S),
			("", pb.FAILED_TTL_S),
			("Fri, 15 Jan 2027 08:01:40 GMT", 100),
		):
			self.assertEqual(pb._retry_after({"Retry-After": text}, now), seconds, text)
		self.assertEqual(pb._retry_after({}, now), pb.FAILED_TTL_S)

	def test_a_crash_is_logged_without_the_key_and_waits(self):
		self.web[DEEPSEEK] = deepseek()
		self.fetch()
		with (
			self.later(pb.CACHE_TTL_S + 1),
			patch.object(pb, "_row", side_effect=RuntimeError("bug")),
			patch("frappe.log_error") as log_error,
		):
			rows = self.fetch()
			self.assertEqual(rows[0]["balance"]["remaining"], 12.5)
			self.assertFalse(self.out["refreshing"])
		log_error.assert_called_once()
		self.assertNotIn("sk-one", repr(log_error.call_args))

	def test_a_cache_outage_shows_nothing_and_raises_nothing(self):
		self.web[DEEPSEEK] = deepseek()
		with (
			patch.object(frappe.cache, "get_value", side_effect=ConnectionError),
			patch.object(frappe.cache, "set_value", side_effect=ConnectionError),
		):
			self.assertEqual(self.fetch(), [])
