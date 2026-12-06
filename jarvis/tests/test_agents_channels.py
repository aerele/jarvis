"""Telegram identity link for user agents (agents framework F6)."""

from __future__ import annotations

import hashlib
from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.agents import api_agents, api_channels, channels, door
from jarvis.chat import user_agent_sync, user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as
from jarvis.tests.test_agents_card import AgentCardCase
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
		# A crashed earlier run may have left a test person disabled.
		for user in (OWNER, OTHER):
			frappe.db.set_value("User", user, "enabled", 1)
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self._start(patch("jarvis.agents.channel_files.voice_ready", return_value=False))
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
		keys.append(channels.account_tries_key(channels.CHANNEL, self.account))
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
		# Cleanup first: a save that raises after the write must not leave the user disabled.
		self.addCleanup(lambda: frappe.db.set_value("User", user, "enabled", 1))
		doc = frappe.get_doc("User", user)
		doc.enabled = 0
		doc.save(ignore_permissions=True)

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
		self.assertEqual(self.session(), {"linked": True, "files": True, "voice": False})
		self.assertEqual(self.row_user(), OWNER)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 1)
		# The next message refreshes the same row; no second row.
		self.assertEqual(self.session(), {"linked": True, "files": True, "voice": False})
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
		self.assertEqual(self.session(), {"linked": True, "files": True, "voice": False})
		self.unshare()
		out = self.session()
		self.assertFalse(out["linked"])
		self.assertIn("share", out["hint"])
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))
		self.assertIsNotNone(user_agents.tool_refusal(self.key, OTHER, "get_list"))

	def test_an_agent_not_on_the_runtime_takes_no_message(self):
		# M2: the web chat's check. A pool change that takes tools back marks the agent Pending;
		# a re-push that failed leaves it Failed. Neither runs a Telegram turn, and no run counts.
		# Round 2 words: Pending "updating" for anyone; Failed the web sentence for the owner.
		self.link()
		said = {
			"Pending": channels.UPDATING,
			"Failed": "This agent is not ready yet. Wait for its sync to finish, or use Retry sync.",
		}
		for status, hint in said.items():
			with self.subTest(status=status):
				frappe.cache.delete(frappe.cache.make_key(f"jarvis:tg_not_ready:{self.agent.name}:{SENDER}"))
				frappe.db.set_value(DOCTYPE, self.agent.name, "sync_status", status)
				out = self.session()
				self.assertEqual(out, {"linked": False, "hint": hint, "silent": False})
				self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))
				self.assertEqual(door.runs_today(self.agent.name, OWNER), 0)
				# Said once per chat per 10 minutes; the plugin keeps quiet when asked to.
				self.assertTrue(self.session()["silent"])
		frappe.db.set_value(DOCTYPE, self.agent.name, "sync_status", "Synced")
		self.assertTrue(self.session()["linked"])

	def test_a_failed_agent_tells_someone_else_it_cannot_answer(self):
		self.share_with(OTHER)
		with patch.object(
			user_agents, "refuse_unusable", side_effect=user_agents.UserAgentUnavailableError("x")
		):
			refusal = channels._admit(self.agent.name, OTHER)
		self.assertTrue(refusal.not_ready)
		self.assertEqual(str(refusal), channels.NOT_AVAILABLE)

	def test_a_group_says_nothing_for_an_agent_not_on_the_runtime(self):
		from jarvis.agents import telegram_groups

		row = frappe.db.get_value(DOCTYPE, self.agent.name, ["name", "owner"], as_dict=True)
		key = telegram_groups.person_key(self.account, "-100123", SENDER)
		channels._write_row(key, OWNER)
		with patch.object(channels, "_admit", return_value=channels._not_ready(channels.UPDATING)):
			out = telegram_groups._admit_linked(row, self.account, "-100123", SENDER, OWNER, "hi")
		self.assertEqual(out, {"action": "ignore"})
		self.assertTrue(frappe.db.exists(SESSION, {"session_key": key}))

	def test_a_not_ready_refusal_keeps_the_senders_row(self):
		# F6: a turn of this sender may still be running on the row; only a real refusal drops it.
		self.link()
		self.assertTrue(self.session()["linked"])
		self.assertTrue(frappe.db.exists(SESSION, {"session_key": self.key}))
		frappe.db.set_value(DOCTYPE, self.agent.name, "sync_status", "Pending")
		self.assertFalse(self.session()["linked"])
		self.assertTrue(frappe.db.exists(SESSION, {"session_key": self.key}))
		frappe.db.set_value(DOCTYPE, self.agent.name, "enabled", 0)
		self.assertFalse(self.session()["linked"])
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))

	def test_a_read_error_after_admission_gives_the_run_back(self):
		# F7: the counted run never leaks, whatever fails between admission and the answer.
		self.link()
		with (
			patch.object(user_agents, "refuse_unusable", side_effect=RuntimeError("database lost")),
			self.assertRaises(RuntimeError),
		):
			self.session()
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 0)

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

	# review fixes (Amendments 10)

	def _link_name(self, sender=SENDER):
		return frappe.db.get_value(LINK, {"sender_id": sender}, "name")

	def _ready(self):
		self.link()
		self.session()
		self.assertEqual(channels.linked_user("telegram", self.account, SENDER), OWNER)
		self.assertIsNone(user_agents.tool_refusal(self.key, OWNER, "get_list"))

	def _assert_cut_off(self):
		self.assertEqual(self.session(), {"linked": False, "hint": channels.HINT})
		self.assertFalse(frappe.db.exists(SESSION, {"session_key": self.key}))
		self.assertIn("not linked", user_agents.tool_refusal(self.key, OWNER, "get_list"))

	def test_desk_revoke_through_controller_cuts_off(self):
		self._ready()
		doc = frappe.get_doc(LINK, self._link_name())
		doc.status = "revoked"
		doc.save(ignore_permissions=True)
		self._assert_cut_off()

	def test_desk_revoke_with_stale_cache_refused_per_tool_call(self):
		self._ready()
		# A raw write (no controller) leaves the 300 s cache in place.
		frappe.db.set_value(LINK, self._link_name(), "status", "revoked")
		self.assertTrue(frappe.cache.get(channels.link_cache_key("telegram", self.account, SENDER)))
		self.assertIn("not linked", user_agents.tool_refusal(self.key, OWNER, "get_list"))

	def test_desk_delete_cuts_off(self):
		self._ready()
		frappe.delete_doc(LINK, self._link_name(), ignore_permissions=True, force=True)
		self._assert_cut_off()

	def test_link_refusal_refuses_when_telegram_is_off(self):
		self._ready()
		frappe.db.set_value(DOCTYPE, self.agent.name, "telegram_enabled", 0)
		self.assertIn("not linked", user_agents.tool_refusal(self.key, OWNER, "get_list"))

	def test_trailing_newline_never_passes_an_id_check(self):
		self.assertTrue(channels._ids_ok("telegram", self.account, SENDER))
		self.assertFalse(channels._ids_ok("telegram", self.account, SENDER + "\n"))
		self.assertFalse(channels._ids_ok("telegram", self.account + "\n", SENDER))
		self.assertIsNone(channels.sender_of_key(self.key + "\n"))
		self.assertIsNone(channels.linked_user("telegram", self.account, SENDER + "\n"))
		self.assertFalse(user_agents.ID_RE.fullmatch(self.account + "\n"))
		self.assertFalse(user_agents.ID_RE.match(self.account + "\n"))
		self.assertFalse(channels.SENDER_RE.match(SENDER + "\n"))
		self.assertFalse(channels.SENDER_RE.fullmatch(SENDER + "\n"))
		self.assertFalse(channels.TOKEN_RE.fullmatch(TOKEN + "\n"))

	def test_session_key_shape_is_strict(self):
		self._ready()
		web = f"agent:{self.account}:dashboard:jarvis-chat-ua-owner-1"
		self.assertIsNone(user_agents.tool_refusal(web, OWNER, "get_list"))
		bad = [
			web + "\n",
			f"agent:{self.account}:dashboard:",
			f"agent:{self.account}:cron:job1",
			f"agent:{self.account}:telegram:direct:{SENDER}\n",
			f"agent:{self.account}:telegram:group:-100",
			f"agent:{self.account}:telegram:direct:0{SENDER}",
			f"agent:{self.account}:subagent:dashboard:collab:x",
			f"agent:{self.account}:",
		]
		for key in bad:
			self.assertIn("not valid", user_agents.tool_refusal(key, OWNER, "get_list") or "", repr(key))

	def test_session_key_must_be_lower_case(self):
		self._ready()
		for key in (
			self.key.upper(),
			self.key.replace("agent:", "Agent:", 1),
			"agent:" + self.account.upper() + self.key[len("agent:" + self.account) :],
		):
			self.assertIn("not valid", user_agents.tool_refusal(key, OWNER, "get_list") or "", key)
		upper_web = f"AGENT:{self.account}:dashboard:jarvis-chat-x"
		self.assertIn("not valid", user_agents.tool_refusal(upper_web, OWNER, "get_list") or "")
		# agent_context fails closed on such a key as well.
		from jarvis.tools import _agent_run_ctx

		with patch.object(_agent_run_ctx, "get_session_key", return_value=self.key.upper()):
			self.assertIsNone(user_agents.agent_context().agent)

	def test_try_counter_always_has_a_ttl(self):
		key = channels.tries_key("telegram", self.account, SENDER)
		self.assertEqual(channels._count_try("telegram", self.account, SENDER), 1)
		ttl = frappe.cache.ttl(key)
		self.assertTrue(0 < ttl <= channels.TRIES_TTL_SEC, ttl)
		self.assertEqual(channels._count_try("telegram", self.account, SENDER), 2)
		self.assertTrue(0 < frappe.cache.ttl(key) <= channels.TRIES_TTL_SEC)

	def test_admit_refusal_is_plain_and_short(self):
		self.link()
		with patch.object(
			door, "admit", side_effect=frappe.ValidationError("<b>Stop</b> <a href='x'>now</a>" + "z" * 600)
		):
			out = self.session()
		self.assertFalse(out["linked"])
		self.assertNotIn("<", out["hint"])
		self.assertTrue(out["hint"].startswith("Stop now"))
		self.assertLessEqual(len(out["hint"]), channels.MAX_HINT)

	def test_purge_link_codes(self):
		def code(label, used_ago=None, expires_ago_h=0, expires_in_h=0):
			doc = frappe.new_doc(CODE)
			expires = add_to_date(now_datetime(), hours=expires_in_h - expires_ago_h)
			doc.update(
				{
					"code_hash": hashlib.sha256(label.encode()).hexdigest(),
					"user": OWNER,
					"agent": self.agent.name,
					"expires_at": expires,
				}
			)
			if used_ago is not None:
				doc.used_at = add_to_date(now_datetime(), hours=-used_ago)
			doc.insert(ignore_permissions=True)
			return doc.name

		old_used = code("a", used_ago=48, expires_in_h=-30)
		old_expired = code("b", expires_ago_h=48)
		fresh_used = code("c", used_ago=1, expires_in_h=1)
		fresh_expired = code("d", expires_ago_h=1)
		live = code("e", expires_in_h=1)
		channels.purge_link_codes()
		left = set(frappe.get_all(CODE, pluck="name"))
		self.assertEqual(left, {fresh_used, fresh_expired, live})
		self.assertNotIn(old_used, left)
		self.assertNotIn(old_expired, left)

	def test_bot_wide_flood_ceiling_still_blocks_every_sender(self):
		with patch.object(channels, "MAX_ACCOUNT_TRIES", 3):
			for sender in (SENDER, SENDER, OTHER_SENDER):
				out = channels.channel_link_claim("ZZZZZZZZ", "telegram", self.account, sender)
				self.assertEqual(out["message"], channels.BAD_CODE)
			# Another sender with a good code is refused once the flood ceiling is hit.
			code = self.code_for()
			out = channels.channel_link_claim(code, "telegram", self.account, "5550003")
			self.assertFalse(out["ok"])
			self.assertIn("Too many", out["message"])
			self.assertFalse(frappe.db.exists(LINK, {"sender_id": "5550003"}))
		ttl = frappe.cache.ttl(channels.account_tries_key("telegram", self.account))
		self.assertTrue(0 < ttl <= channels.TRIES_TTL_SEC)

	def test_the_flood_ceiling_is_far_above_the_per_sender_limit(self):
		self.assertGreaterEqual(channels.MAX_ACCOUNT_TRIES, 500)

	def strangers_fail(self, count):
		"""``count`` different senders each fail one claim on this bot."""
		keys = []
		for i in range(count):
			sender = str(7000000 + i)
			keys.append(channels.tries_key(channels.CHANNEL, self.account, sender))
			channels.channel_link_claim("ZZZZZZZZ", "telegram", self.account, sender)
		self.addCleanup(lambda: frappe.cache.delete(*keys))

	def test_strangers_failures_do_not_block_another_sender_with_a_valid_code(self):
		self.strangers_fail(60)  # more than the old bot-wide limit of 50
		code = self.code_for()
		out = channels.channel_link_claim(code, "telegram", self.account, OTHER_SENDER)
		self.assertTrue(out["ok"], out)
		self.assertTrue(frappe.db.exists(LINK, {"sender_id": OTHER_SENDER, "status": "active"}))

	def test_the_noisy_sender_stays_blocked_and_is_told_when_to_retry(self):
		self.strangers_fail(60)
		for _ in range(50):
			channels.channel_link_claim("ZZZZZZZZ", "telegram", self.account, SENDER)
		code = self.code_for()
		out = channels.channel_link_claim(code, "telegram", self.account, SENDER)
		self.assertFalse(out["ok"])
		self.assertRegex(out["message"], r"Try again in (\d+) minutes?")
		self.assertNotIn("Wait one hour", out["message"])
		self.assertFalse(frappe.db.exists(LINK, {"sender_id": SENDER}))
		# and the other sender with a valid code still links
		out = channels.channel_link_claim(code, "telegram", self.account, OTHER_SENDER)
		self.assertTrue(out["ok"], out)

	def test_good_claims_do_not_count_against_the_bot(self):
		with patch.object(channels, "MAX_ACCOUNT_TRIES", 1):
			self.link()
			self.assertFalse(frappe.cache.get(channels.account_tries_key("telegram", self.account)))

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
		resp.json.return_value = {"ok": True, "result": {"message_id": 5}}
		with patch("jarvis.agents.channels.requests.post", return_value=resp) as post:
			self.assertTrue(channels.send(OWNER, self.agent.name, "Report ready."))
		url = post.call_args.args[0]
		self.assertEqual(url, f"https://api.telegram.org/bot{TOKEN}/sendMessage")
		self.assertEqual(
			post.call_args.kwargs["json"],
			{
				"chat_id": SENDER,
				"text": "Report ready.",
				"parse_mode": "HTML",
				"link_preview_options": {"is_disabled": True},
			},
		)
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
				{"linked": True, "files": True, "voice": False},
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
				self.assertEqual(out, {"linked": True, "files": True, "voice": False})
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


class TestTelegramSettings(AgentCardCase):
	"""The settings dialog's Telegram section: the owner switches the bot on and gives its token
	through ``update_agent``; the DTO says whether a token is saved, never the token."""

	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.agents.channels.requests.get", side_effect=OSError("offline")))
		self.agent = self.make_agent(agent_name="Bot owner")

	def dto(self, user=OWNER):
		return self.api(api_agents.get_agent, user, self.agent.name)

	def share(self, agent, *principals):
		self.api(
			api_agents.set_access,
			OWNER,
			agent.name,
			"Shared",
			[{"type": t, "principal": p} for t, p in principals],
		)

	def update(self, **fields):
		return self.api(api_agents.update_agent, OWNER, self.agent.name, **fields)

	def test_a_new_agent_has_no_bot_and_no_saved_token(self):
		telegram = self.dto()["telegram"]
		self.assertEqual((telegram["enabled"], telegram["token_set"]), (False, False))

	def test_the_owner_turns_the_bot_on_with_a_token_and_never_sees_it_again(self):
		out = self.update(telegram_enabled=1, telegram_bot_token=TOKEN)
		self.assertEqual((out["telegram"]["enabled"], out["telegram"]["token_set"]), (True, True))
		self.assertEqual(out["sync"]["status"], "Pending")
		for dto in (out, self.dto(), *self.api(api_agents.list_agents, OWNER)):
			self.assertNotIn(TOKEN, frappe.as_json(dto))

	def test_switching_off_keeps_the_saved_token_and_on_again_needs_no_new_one(self):
		self.update(telegram_enabled=1, telegram_bot_token=TOKEN)
		off = self.update(telegram_enabled=0)
		self.assertEqual((off["telegram"]["enabled"], off["telegram"]["token_set"]), (False, True))
		on = self.update(telegram_enabled=1)
		self.assertEqual((on["telegram"]["enabled"], on["telegram"]["token_set"]), (True, True))

	def test_replacing_the_token_keeps_the_switch_on(self):
		self.update(telegram_enabled=1, telegram_bot_token=TOKEN)
		out = self.update(telegram_bot_token=OTHER_TOKEN)
		self.assertEqual((out["telegram"]["enabled"], out["telegram"]["token_set"]), (True, True))
		self.assertEqual(channels._token(self.agent.name), OTHER_TOKEN)

	def test_on_without_a_token_is_refused_in_plain_words(self):
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as raised:
			api_agents.update_agent(self.agent.name, telegram_enabled=1)
		self.assertIn("Add the Telegram bot token from BotFather first.", str(raised.exception))
		self.assertFalse(self.dto()["telegram"]["enabled"])

	def test_a_token_with_the_wrong_shape_is_refused_and_never_echoed(self):
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as raised:
			api_agents.update_agent(self.agent.name, telegram_enabled=1, telegram_bot_token="not-a-token")
		self.assertIn(
			"The Telegram bot token is not valid. Copy it again from BotFather.", str(raised.exception)
		)
		self.assertNotIn("not-a-token", str(raised.exception))
		self.assertFalse(self.dto()["telegram"]["token_set"])

	def test_another_agents_bot_is_refused(self):
		self.make_agent(agent_name="Has the bot", telegram_enabled=1, telegram_bot_token=TOKEN)
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as raised:
			api_agents.update_agent(self.agent.name, telegram_enabled=1, telegram_bot_token=TOKEN)
		self.assertIn("Each agent needs its own bot.", str(raised.exception))

	def test_a_shared_person_cannot_change_it_and_never_learns_a_token_exists(self):
		self.update(telegram_enabled=1, telegram_bot_token=TOKEN)
		self.share(self.agent, ("User", OTHER))
		dto = self.dto(OTHER)
		self.assertEqual((dto["telegram"]["enabled"], dto["telegram"]["token_set"]), (True, False))
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_agents.update_agent(self.agent.name, telegram_enabled=0)
		self.assertNotIn(TOKEN, frappe.as_json(dto))

	def test_only_the_owners_token_counts_for_each_agent_in_a_list(self):
		other = self.make_agent(agent_name="No bot")
		self.update(telegram_enabled=1, telegram_bot_token=TOKEN)
		by_name = {r["name"]: r["telegram"]["token_set"] for r in self.api(api_agents.list_agents, OWNER)}
		self.assertEqual((by_name[self.agent.name], by_name[other.name]), (True, False))
