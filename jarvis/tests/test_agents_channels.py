"""Telegram identity link for user agents (agents framework F6)."""

from __future__ import annotations

import hashlib
from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.agents import api_channels, channels, door
from jarvis.chat import user_agent_sync, user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as
from jarvis.tests.test_api import _FakeRequest

LINK = "Jarvis Channel Link"
CODE = "Jarvis Channel Link Code"
SESSION = "Jarvis Chat Session"
TOKEN = "123456789:AAH" + "x" * 32
OTHER_TOKEN = "987654321:BBH" + "y" * 32
SENDER = "5550001"
OTHER_SENDER = "5550002"


class TestChannelLink(UserAgentCase):
	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		# No network: the bot name lookup (getMe) fails closed to "".
		self._start(patch("jarvis.agents.channels.requests.get", side_effect=OSError("offline")))
		frappe.db.delete(LINK)
		frappe.db.delete(CODE)
		self.agent = self.make_agent(tools_json='["get_list"]', telegram_enabled=1, telegram_bot_token=TOKEN)
		self.account = self.agent.agent_id
		self.key = channels.session_key_for(self.account, SENDER)
		self._clean_redis(self.agent.name)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	# helpers

	def _clean_redis(self, agent_name):
		"""Redis does not roll back with the test: start and end from zero."""
		keys = [door.budget_key(agent_name, u) for u in (OWNER, OTHER)]
		for sender in (SENDER, OTHER_SENDER):
			keys.append(channels.link_cache_key(channels.CHANNEL, self.account, sender))
			keys.append(channels.tries_key(channels.CHANNEL, self.account, sender))
		frappe.cache.delete(*keys)
		self.addCleanup(lambda: frappe.cache.delete(*keys))

	def code_for(self, user=OWNER, agent=None):
		with _as(user):
			return api_channels.start_channel_link(agent or self.agent.name)["data"]["code"]

	def link(self, user=OWNER, sender=SENDER):
		code = self.code_for(user)
		out = channels.channel_link_claim(code, channels.CHANNEL, self.account, sender)
		self.assertTrue(out["ok"], out)
		return out

	def session(self, sender=SENDER):
		key = channels.session_key_for(self.account, sender)
		return channels.channel_session(key, channels.CHANNEL, self.account, sender)

	def row_user(self, sender=SENDER):
		return frappe.db.get_value(
			SESSION, {"session_key": channels.session_key_for(self.account, sender)}, "user"
		)

	def share_with(self, user):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)
			doc.visibility = "Shared"
			doc.set("access", [{"principal_type": "User", "principal": user}])
			doc.save()

	def unshare(self):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)
			doc.visibility = "Private"
			doc.set("access", [])
			doc.save()

	def disable_user(self, user):
		doc = frappe.get_doc("User", user)
		doc.enabled = 0
		doc.save(ignore_permissions=True)
		self.addCleanup(lambda: frappe.db.set_value("User", user, "enabled", 1))

	# link codes

	def test_start_link_code_shape_and_hash_only(self):
		with _as(OWNER):
			data = api_channels.start_channel_link(self.agent.name)["data"]
		code = data["code"]
		self.assertEqual(len(code), 8)
		self.assertTrue(set(code) <= set(channels.CODE_ALPHABET))
		self.assertIn("expires_at", data)
		self.assertIn("bot_username", data)
		stored = frappe.get_all(CODE, fields=["code_hash", "user", "agent"])
		self.assertEqual(len(stored), 1)
		self.assertEqual(stored[0].code_hash, hashlib.sha256(code.encode()).hexdigest())
		self.assertEqual((stored[0].user, stored[0].agent), (OWNER, self.agent.name))
		self.assertFalse(frappe.db.exists(CODE, {"code_hash": code}))

	def test_start_link_needs_use_and_telegram(self):
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_channels.start_channel_link(self.agent.name)
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_enabled", 0)
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_channels.start_channel_link(self.agent.name)

	def test_claim_valid_code_links(self):
		out = self.link()
		self.assertIn("linked", out["message"].lower())
		row = frappe.db.get_value(
			LINK,
			{"channel": "telegram", "account": self.account, "sender_id": SENDER},
			["user", "status"],
			as_dict=True,
		)
		self.assertEqual((row.user, row.status), (OWNER, "active"))
		self.assertTrue(frappe.db.get_value(CODE, {"user": OWNER}, "used_at"))

	def test_claim_expired_code_refused(self):
		code = self.code_for()
		frappe.db.set_value(CODE, {"user": OWNER}, "expires_at", add_to_date(now_datetime(), minutes=-1))
		out = channels.channel_link_claim(code, "telegram", self.account, SENDER)
		self.assertFalse(out["ok"])
		self.assertFalse(frappe.db.exists(LINK, {"sender_id": SENDER}))

	def test_claim_reused_code_refused(self):
		code = self.code_for()
		self.assertTrue(channels.channel_link_claim(code, "telegram", self.account, SENDER)["ok"])
		out = channels.channel_link_claim(code, "telegram", self.account, OTHER_SENDER)
		self.assertFalse(out["ok"])
		self.assertFalse(frappe.db.exists(LINK, {"sender_id": OTHER_SENDER}))

	def test_claim_code_for_other_agent_refused(self):
		other = self.make_agent(
			agent_name="Second", tools_json='["get_list"]', telegram_enabled=1, telegram_bot_token=OTHER_TOKEN
		)
		code = self.code_for(agent=other.name)
		out = channels.channel_link_claim(code, "telegram", self.account, SENDER)
		self.assertFalse(out["ok"])
		self.assertFalse(frappe.db.exists(LINK, {"sender_id": SENDER}))

	def test_link_attempts_limited(self):
		for _ in range(channels.MAX_TRIES):
			self.assertFalse(channels.channel_link_claim("ZZZZZZZZ", "telegram", self.account, SENDER)["ok"])
		# The sixth try in the hour is refused before any compare, even with a good code.
		code = self.code_for()
		out = channels.channel_link_claim(code, "telegram", self.account, SENDER)
		self.assertFalse(out["ok"])
		self.assertIn("Too many", out["message"])
		self.assertFalse(frappe.db.exists(LINK, {"sender_id": SENDER}))
		self.assertFalse(frappe.db.get_value(CODE, {"user": OWNER}, "used_at"))

	def test_one_sender_maps_to_one_user_and_one_link_per_user(self):
		self.share_with(OTHER)
		self.link(OWNER, SENDER)
		self.link(OTHER, SENDER)
		rows = frappe.get_all(LINK, filters={"sender_id": SENDER}, fields=["user", "status"])
		self.assertEqual([(r.user, r.status) for r in rows], [(OTHER, "active")])
		# A second sender for the same person replaces the first link.
		self.link(OTHER, OTHER_SENDER)
		active = frappe.get_all(LINK, filters={"user": OTHER, "status": "active"}, pluck="sender_id")
		self.assertEqual(active, [OTHER_SENDER])

	# channel_session

	def test_channel_session_unlinked_no_row(self):
		out = self.session()
		self.assertEqual(out, {"linked": False, "hint": channels.HINT})
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 0)

	def test_channel_session_linked_creates_row_with_user(self):
		self.link()
		self.assertEqual(self.session(), {"linked": True})
		self.assertEqual(self.row_user(), OWNER)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 1)
		# The next message refreshes the same row; no second row.
		self.assertEqual(self.session(), {"linked": True})
		self.assertEqual(frappe.db.count(SESSION, {"session_key": self.key}), 1)

	def test_channel_session_key_must_match_sender(self):
		self.link()
		forged = channels.session_key_for(self.account, OTHER_SENDER)
		out = channels.channel_session(forged, "telegram", self.account, SENDER)
		self.assertFalse(out["linked"])
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": forged}))
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))

	def test_channel_session_passes_device_check(self):
		from jarvis.chat.device import session_device_is_stale

		frappe.db.set_single_value("Jarvis Settings", "chat_device_id", "dev-af-c")
		self.link()
		self.session()
		row_device = frappe.db.get_value(SESSION, {"session_key": self.key}, "chat_device_id")
		self.assertEqual(row_device, "dev-af-c")
		self.assertFalse(session_device_is_stale(row_device, "dev-af-c"))

	def test_channel_session_unshared_user_refused(self):
		self.share_with(OTHER)
		self.link(OTHER)
		self.assertEqual(self.session(), {"linked": True})
		self.unshare()
		out = self.session()
		self.assertFalse(out["linked"])
		self.assertIn("share", out["hint"])
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))
		self.assertIsNotNone(user_agents.tool_refusal(self.key, OTHER, "get_list"))

	def test_agent_disable_stops_next_message(self):
		self.link()
		self.session()
		frappe.db.set_value(DOCTYPE, self.agent.name, "enabled", 0)
		self.assertFalse(self.session()["linked"])
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))

	# revocation

	def test_unlink_clears_cache_deletes_session_rows_and_next_call_refused(self):
		self.link()
		self.session()
		cache_key = channels.link_cache_key("telegram", self.account, SENDER)
		self.assertEqual(channels.linked_user("telegram", self.account, SENDER), OWNER)
		self.assertTrue(frappe.cache.get(cache_key))
		with _as(OWNER):
			out = api_channels.unlink_channel(self.agent.name)
		self.assertEqual(out["data"], {"agent": self.agent.name, "linked": False})
		self.assertFalse(frappe.cache.get(cache_key))
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))
		self.assertEqual(frappe.db.get_value(LINK, {"sender_id": SENDER}, "status"), "revoked")
		self.assertEqual(self.session(), {"linked": False, "hint": channels.HINT})
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))

	def test_tool_refusal_requires_active_link(self):
		self.link()
		self.session()
		self.assertIsNone(user_agents.tool_refusal(self.key, OWNER, "get_list"))
		# A row left behind (written by any other path) still cannot act once the link is gone.
		frappe.db.set_value(LINK, {"sender_id": SENDER}, "status", "revoked")
		channels.forget("telegram", self.account, SENDER)
		self.assertIn("not linked", user_agents.tool_refusal(self.key, OWNER, "get_list"))
		self.assertIsNone(user_agents.tool_refusal("agent:main:dashboard:x", OWNER, "get_list"))

	def test_revoke_and_user_disable_delete_session_rows(self):
		self.share_with(OTHER)
		self.link(OTHER)
		self.session()
		self.assertEqual(self.row_user(), OTHER)
		self.unshare()
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))
		self.share_with(OTHER)
		self.session()
		self.assertEqual(self.row_user(), OTHER)
		self.disable_user(OTHER)
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))
		self.assertFalse(self.session()["linked"])

	def test_user_disable_clears_cache(self):
		self.link()
		cache_key = channels.link_cache_key("telegram", self.account, SENDER)
		channels.linked_user("telegram", self.account, SENDER)
		self.assertTrue(frappe.cache.get(cache_key))
		self.disable_user(OWNER)
		self.assertFalse(frappe.cache.get(cache_key))

	def test_agent_delete_revokes_links_and_codes(self):
		self.link()
		self.session()
		self.code_for()
		with _as(OWNER):
			frappe.delete_doc(DOCTYPE, self.agent.name)
		self.assertFalse(frappe.db.exists(CODE, {"agent": self.agent.name}))
		self.assertFalse(frappe.db.exists(LINK, {"account": self.account, "status": "active"}))
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))

	# outbound

	def test_send_uses_linked_sender(self):
		self.link()
		resp = MagicMock(status_code=200)
		resp.json.return_value = {"ok": True}
		with patch("jarvis.agents.channels.requests.post", return_value=resp) as post:
			self.assertTrue(channels.send(OWNER, self.agent.name, "Report ready."))
		url = post.call_args.args[0]
		self.assertEqual(url, f"https://api.telegram.org/bot{TOKEN}/sendMessage")
		self.assertEqual(post.call_args.kwargs["json"], {"chat_id": SENDER, "text": "Report ready."})
		self.assertFalse(channels.send(OTHER, self.agent.name, "Report ready."))

	def test_send_failure_never_logs_token(self):
		self.link()
		before = frappe.db.count("Error Log")
		with patch("jarvis.agents.channels.requests.post", side_effect=RuntimeError(f"boom {TOKEN}")):
			self.assertFalse(channels.send(OWNER, self.agent.name, "x"))
		logs = frappe.get_all("Error Log", fields=["method", "error"], order_by="creation desc", limit=5)
		self.assertGreaterEqual(frappe.db.count("Error Log"), before)
		for log in logs:
			self.assertNotIn(TOKEN, (log.method or "") + (log.error or ""))

	# plugin endpoints

	def test_plugin_endpoints_refuse_unsigned_calls(self):
		from jarvis import api

		for fn, kwargs in (
			(api.channel_session, {"channel": "telegram", "account": self.account, "sender_id": SENDER}),
			(
				api.channel_link_claim,
				{"code": "ABCDEFGH", "channel": "telegram", "account": self.account, "sender_id": SENDER},
			),
		):
			with self.subTest(fn=fn.__name__), patch.object(frappe, "request", _FakeRequest({}), create=True):
				frappe.local.response.http_status_code = None
				out = fn(**kwargs)
				self.assertFalse(out.get("ok", False))
				self.assertEqual(frappe.local.response.http_status_code, 401)
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))
		self.assertFalse(frappe.db.exists(LINK, {"sender_id": SENDER}))

	def test_plugin_endpoints_use_the_signed_session_key(self):
		from jarvis import api

		code = self.code_for()
		with patch("jarvis.api.validate_plugin_request", return_value=self.key):
			claimed = api.channel_link_claim(
				code=code, channel="telegram", account=self.account, sender_id=SENDER
			)
			self.assertTrue(claimed["ok"], claimed)
			self.assertEqual(
				api.channel_session(channel="telegram", account=self.account, sender_id=SENDER),
				{"linked": True},
			)
			# A body key that differs from the signed header is refused.
			out = api.channel_session(
				session_key=channels.session_key_for(self.account, OTHER_SENDER),
				channel="telegram",
				account=self.account,
				sender_id=SENDER,
			)
			self.assertFalse(out["linked"])
		with patch("jarvis.api.validate_plugin_request", return_value="agent:main:dashboard:x"):
			out = api.channel_session(channel="telegram", account=self.account, sender_id=SENDER)
			self.assertFalse(out["linked"])

	def test_plugin_endpoints_work_as_guest(self):
		"""The signed plugin call has no Frappe user (Guest): the claim, the row and the
		door still work, and the row maps the key to the linked person."""
		from jarvis import api

		code = self.code_for()
		frappe.set_user("Guest")
		try:
			with patch("jarvis.api.validate_plugin_request", return_value=self.key):
				claimed = api.channel_link_claim(
					code=code, channel="telegram", account=self.account, sender_id=SENDER
				)
				self.assertTrue(claimed["ok"], claimed)
				out = api.channel_session(channel="telegram", account=self.account, sender_id=SENDER)
				self.assertEqual(out, {"linked": True})
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(self.row_user(), OWNER)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 1)

	# card and sync

	def test_bad_or_shared_token_refused_on_card(self):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)
			doc.telegram_bot_token = "not-a-token"
			with self.assertRaises(frappe.ValidationError) as raised:
				doc.save()
		self.assertNotIn("not-a-token", str(raised.exception))
		with self.assertRaises(frappe.ValidationError):
			self.make_agent(agent_name="Copy", telegram_enabled=1, telegram_bot_token=TOKEN)

	def test_sync_payload_token_never_logged(self):
		from jarvis.chat import user_agents_api
		from jarvis.exceptions import AdminUnreachableError

		payload = user_agent_sync.build_payload()
		entry = next(e for e in payload if e["id"] == self.account)
		self.assertEqual(entry["telegram"], {"token": TOKEN, "account": self.account})
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_enabled", 0)
		entry = next(e for e in user_agent_sync.build_payload() if e["id"] == self.account)
		self.assertNotIn("telegram", entry)
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_enabled", 1)

		before = frappe.db.count("Error Log")
		with (
			patch(
				"jarvis.admin_client.post_push_user_agents",
				side_effect=AdminUnreachableError(f"down {TOKEN}"),
			),
			patch("jarvis._redis_lock.redis_lock") as lock,
			patch.object(frappe.db, "rollback"),
		):
			lock.return_value.__enter__.return_value = True
			user_agent_sync.run_sync()
		self.assertGreaterEqual(frappe.db.count("Error Log"), before)
		for log in frappe.get_all("Error Log", fields=["error"], order_by="creation desc", limit=5):
			self.assertNotIn(TOKEN, log.error or "")
		row = frappe.db.get_value(DOCTYPE, self.agent.name, "*", as_dict=True)
		self.assertNotIn(TOKEN, frappe.as_json(row))
		self.assertNotIn(TOKEN, frappe.as_json(user_agents_api._shape(row)))
