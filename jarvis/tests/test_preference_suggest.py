"""Tests for the in-chat preference suggestion card (Phase 3):
``jarvis.learning.preference_suggest`` (the post-turn offer job, its
anti-annoyance gates, daily housekeeping) and the card endpoints in
``jarvis.chat.preferences_api``.
"""

from __future__ import annotations

from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, add_to_date, now_datetime, nowdate

from jarvis import _redis_lock
from jarvis.chat import preferences, preferences_api
from jarvis.learning import preference_suggest as ps
from jarvis.permissions import JARVIS_USER_ROLE, ensure_jarvis_user_role
from jarvis.tests import _singles_snapshot

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
SETTINGS = "Jarvis Settings"
PREFERENCE = "Jarvis User Preference"
SUGGESTION = "Jarvis Preference Suggestion"

USER_A = "prefsugg-a@example.com"
USER_B = "prefsugg-b@example.com"
_SETTINGS_FIELDS = (
	"personalise_enabled",
	"chat_preference_suggestions_enabled",
	"preference_suggestion_daily_cap",
)


def _ensure_user(email: str) -> str:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"send_welcome_email": 0,
				"enabled": 1,
				"user_type": "System User",
			}
		).insert(ignore_permissions=True)
	ensure_jarvis_user_role()
	if JARVIS_USER_ROLE not in frappe.get_roles(email):
		frappe.get_doc("User", email).add_roles(JARVIS_USER_ROLE)
	frappe.db.commit()
	return email


class PrefSuggestCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		_ensure_user(USER_A)
		_ensure_user(USER_B)

	def setUp(self):
		frappe.set_user("Administrator")
		self._settings_before = _singles_snapshot.snapshot(SETTINGS, _SETTINGS_FIELDS)
		self._set(
			personalise_enabled=1, chat_preference_suggestions_enabled=1, preference_suggestion_daily_cap=1
		)
		self._clear_user_keys()
		self._published = []
		patcher = mock.patch(
			"jarvis.chat.events.publish_to_user", side_effect=lambda u, p: self._published.append((u, p))
		)
		patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		convs = frappe.get_all(CONV, filters={"title": "prefsugg test"}, pluck="name") or [""]
		frappe.db.delete(MSG, {"conversation": ["in", convs]})
		for dt in (SUGGESTION, PREFERENCE):
			frappe.db.delete(dt, {"user": ["in", [USER_A, USER_B]]})
		frappe.db.delete(CONV, {"title": "prefsugg test"})
		_singles_snapshot.restore(SETTINGS, self._settings_before)
		frappe.db.commit()
		self._clear_user_keys()
		for u in (USER_A, USER_B):
			preferences.clear_cache(u)

	# -- fixtures ----------------------------------------------------------- #
	def _set(self, **fields):
		for k, v in fields.items():
			frappe.db.set_single_value(SETTINGS, k, v, update_modified=False)
		frappe.db.commit()

	def _clear_user_keys(self):
		cache = frappe.cache()
		for u in (USER_A, USER_B):
			cache.delete_value(ps._GAP_KEY.format(user=u))
			cache.delete_value(ps._DAY_KEY.format(user=u, day=nowdate()))

	def _chat(
		self, owner=USER_A, user_texts=("hello", "send me the sales report"), error=None, minutes_apart=5
	):
		"""A finished chat: alternating user/assistant rows, the last user message
		newest. User rows are spaced ``minutes_apart`` so the chat is not 'fast'."""
		frappe.set_user(owner)
		conv = frappe.get_doc({"doctype": CONV, "title": "prefsugg test"}).insert(ignore_permissions=True)
		frappe.set_user("Administrator")
		seq = 0
		n = len(user_texts)
		last = None
		for i, text in enumerate(user_texts):
			ago = (n - i) * minutes_apart
			for role, content in (("user", text), ("assistant", "Here you go.")):
				seq += 1
				doc = frappe.get_doc(
					{
						"doctype": MSG,
						"conversation": conv.name,
						"seq": seq,
						"role": role,
						"content": content,
						"error": error if (role == "assistant" and i == n - 1) else None,
					}
				)
				doc.insert(ignore_permissions=True)
				frappe.db.set_value(
					MSG,
					doc.name,
					{
						"owner": owner if role == "user" else "Administrator",
						"creation": add_to_date(now_datetime(), minutes=-ago),
					},
					update_modified=False,
				)
				last = doc.name
		frappe.db.commit()
		return conv.name, last

	def _suggestion(
		self, user=USER_A, pref_type="report_format", value="pdf", status="Ready", explicit=0, **extra
	):
		doc = frappe.get_doc(
			{
				"doctype": SUGGESTION,
				"user": user,
				"pref_type": pref_type,
				"value": value,
				"status": status,
				"explicit": explicit,
				"next_eligible_at": extra.pop("next_eligible_at", add_days(now_datetime(), -1)),
				**extra,
			}
		)
		doc.append("evidence", {"conversation": None, "day": nowdate(), "quote": "report as PDF"})
		doc.insert(ignore_permissions=True)
		frappe.db.commit()
		return doc.name

	def _offer(self, conv, user=USER_A):
		return ps._maybe_offer(conv, user)


class TestOfferJob(PrefSuggestCase):
	def test_offers_a_relevant_ready_suggestion(self):
		name = self._suggestion()
		conv, anchor = self._chat()
		self.assertEqual(self._offer(conv), name)
		row = frappe.db.get_value(
			SUGGESTION, name, ["status", "shown_conversation", "anchor_message"], as_dict=True
		)
		self.assertEqual((row.status, row.shown_conversation, row.anchor_message), ("Shown", conv, anchor))
		self.assertEqual(len(self._published), 1)
		user, payload = self._published[0]
		self.assertEqual(user, USER_A)
		self.assertEqual(payload["kind"], "preference:suggest")
		self.assertEqual(payload["suggestion"]["anchor_message"], anchor)
		self.assertIn("Make it your default?", payload["suggestion"]["text"])
		self.assertEqual(payload["suggestion"]["evidence"][0]["quote"], "report as PDF")

	def test_one_card_per_conversation(self):
		self._suggestion()
		self._suggestion(pref_type="tone", value="formal")
		conv, _ = self._chat()
		self.assertTrue(self._offer(conv))
		self._clear_user_keys()
		self.assertIsNone(self._offer(conv))

	def test_daily_cap(self):
		self._suggestion()
		self._suggestion(pref_type="tone", value="formal")
		c1, _ = self._chat()
		c2, _ = self._chat()
		self.assertTrue(self._offer(c1))
		frappe.cache().delete_value(ps._GAP_KEY.format(user=USER_A))  # isolate the cap from the gap
		self.assertIsNone(self._offer(c2))
		self._set(preference_suggestion_daily_cap=2)
		self.assertTrue(self._offer(c2))

	def test_cap_zero_turns_cards_off(self):
		self._suggestion()
		self._set(preference_suggestion_daily_cap=0)
		conv, _ = self._chat()
		self.assertIsNone(self._offer(conv))

	def test_gap_between_cards(self):
		self._suggestion()
		self._suggestion(pref_type="tone", value="formal")
		self._set(preference_suggestion_daily_cap=5)
		c1, _ = self._chat()
		c2, _ = self._chat()
		self.assertTrue(self._offer(c1))
		self.assertIsNone(self._offer(c2))

	def test_not_on_the_first_turn(self):
		self._suggestion()
		conv, _ = self._chat(user_texts=("send me the sales report",))
		self.assertIsNone(self._offer(conv))

	def test_not_while_moving_fast(self):
		self._suggestion()
		conv, _ = self._chat(user_texts=("report", "report again", "the report"), minutes_apart=0.2)
		self.assertIsNone(self._offer(conv))

	def test_topic_must_fit(self):
		self._suggestion()
		conv, _ = self._chat(user_texts=("hello", "who is on leave today"))
		self.assertIsNone(self._offer(conv))

	def test_explicit_skips_topic_match(self):
		self._suggestion(explicit=1)
		conv, _ = self._chat(user_texts=("hello", "who is on leave today"))
		self.assertTrue(self._offer(conv))

	def test_general_types_fit_any_turn(self):
		self._suggestion(pref_type="tone", value="formal")
		conv, _ = self._chat(user_texts=("hello", "who is on leave today"))
		self.assertTrue(self._offer(conv))

	def test_not_after_an_errored_reply(self):
		self._suggestion()
		conv, _ = self._chat(error="boom")
		self.assertIsNone(self._offer(conv))

	def test_only_for_the_conversation_owner(self):
		self._suggestion(user=USER_B)
		conv, _ = self._chat(owner=USER_A)
		self.assertIsNone(self._offer(conv, user=USER_B))

	def test_switched_off(self):
		self._suggestion()
		self._set(chat_preference_suggestions_enabled=0)
		conv, _ = self._chat()
		self.assertIsNone(self._offer(conv))

	def test_snoozed_waits_until_eligible(self):
		self._suggestion(status="Snoozed", next_eligible_at=add_days(now_datetime(), 5))
		conv, _ = self._chat()
		self.assertIsNone(self._offer(conv))

	def test_shares_the_post_turn_slot_with_the_wiki_nudge(self):
		self._suggestion()
		conv, _ = self._chat()
		_redis_lock.claim(ps.POSTTURN_CARD_KEY.format(conv=conv), 60)
		try:
			self.assertIsNone(self._offer(conv))
		finally:
			frappe.cache().delete_value(ps.POSTTURN_CARD_KEY.format(conv=conv))

	def test_not_while_a_confirmation_card_waits(self):
		self._suggestion()
		conv, _ = self._chat()
		with mock.patch("jarvis.chat.turn_message_binding._has_pending_card", return_value=True):
			self.assertIsNone(self._offer(conv))


class TestCardEndpoints(PrefSuggestCase):
	def _shown(self, **kw):
		name = self._suggestion(**kw)
		conv, _ = self._chat()
		self.assertEqual(self._offer(conv), name)
		return name, conv

	def test_pending_suggestion_survives_reload(self):
		name, conv = self._shown()
		frappe.set_user(USER_A)
		self.assertEqual(preferences_api.get_pending_suggestion(conv)["suggestion"]["name"], name)
		frappe.set_user(USER_B)
		self.assertIsNone(preferences_api.get_pending_suggestion(conv)["suggestion"])

	def test_yes_saves_the_preference(self):
		name, _ = self._shown()
		frappe.set_user(USER_A)
		out = preferences_api.respond_to_suggestion(name, "yes")
		self.assertEqual(out["status"], "Accepted")
		self.assertEqual(out["preference"]["statement"], "Report format: PDF")
		self.assertEqual(preferences.active_pairs(USER_A), [("report_format", "pdf")])
		# A double-click returns the same receipt.
		again = preferences_api.respond_to_suggestion(name, "yes")
		self.assertEqual(again["preference"]["name"], out["preference"]["name"])

	def test_undo_after_yes(self):
		name, _ = self._shown()
		frappe.set_user(USER_A)
		pref = preferences_api.respond_to_suggestion(name, "yes")["preference"]["name"]
		preferences_api.undo_preference(pref)
		self.assertEqual(preferences.active_pairs(USER_A), [])
		self.assertEqual(frappe.db.get_value(SUGGESTION, name, "status"), "Undone")

	def test_no_declines(self):
		name, _ = self._shown()
		frappe.set_user(USER_A)
		self.assertEqual(preferences_api.respond_to_suggestion(name, "no")["status"], "Declined")

	def test_not_now_ladder(self):
		name, _ = self._shown()
		frappe.set_user(USER_A)
		self.assertEqual(preferences_api.respond_to_suggestion(name, "later")["status"], "Snoozed")
		first = frappe.db.get_value(SUGGESTION, name, "next_eligible_at")
		self.assertGreater(first, add_days(now_datetime(), 13))
		for expected in ("Snoozed", "Declined"):
			frappe.db.set_value(SUGGESTION, name, "status", "Shown")
			self.assertEqual(preferences_api.respond_to_suggestion(name, "later")["status"], expected)

	def test_cannot_answer_another_users_card(self):
		name, _ = self._shown()
		frappe.set_user(USER_B)
		with self.assertRaises(frappe.PermissionError):
			preferences_api.respond_to_suggestion(name, "yes")

	def test_closed_card_cannot_be_answered(self):
		name, _ = self._shown()
		frappe.set_user(USER_A)
		preferences_api.respond_to_suggestion(name, "no")
		with self.assertRaises(frappe.ValidationError):
			preferences_api.respond_to_suggestion(name, "yes")

	def test_mark_seen(self):
		name, _ = self._shown()
		frappe.set_user(USER_A)
		preferences_api.mark_suggestion_seen(name)
		self.assertEqual(frappe.db.get_value(SUGGESTION, name, "seen"), 1)


class TestHousekeeping(PrefSuggestCase):
	def test_seen_but_ignored_waits_and_is_not_a_not_now(self):
		name = self._suggestion(status="Shown", seen=1, shown_at=add_days(now_datetime(), -2))
		ps.daily_housekeeping()
		row = frappe.db.get_value(
			SUGGESTION, name, ["status", "snooze_count", "ignored_count", "next_eligible_at"], as_dict=True
		)
		self.assertEqual((row.status, row.snooze_count, row.ignored_count), ("Snoozed", 0, 1))
		self.assertGreater(row.next_eligible_at, add_days(now_datetime(), 13))

	def test_ignoring_many_times_never_declines(self):
		name = self._suggestion(status="Shown", seen=1, shown_at=add_days(now_datetime(), -2))
		for _ in range(5):
			frappe.db.set_value(
				SUGGESTION, name, {"status": "Shown", "seen": 1, "shown_at": add_days(now_datetime(), -2)}
			)
			ps.daily_housekeeping()
		row = frappe.db.get_value(
			SUGGESTION, name, ["status", "ignored_count", "next_eligible_at"], as_dict=True
		)
		self.assertEqual((row.status, row.ignored_count), ("Snoozed", 5))
		self.assertGreater(row.next_eligible_at, add_days(now_datetime(), 89))

	def test_never_seen_goes_back_to_ready(self):
		name = self._suggestion(status="Shown", seen=0, shown_at=add_days(now_datetime(), -2))
		ps.daily_housekeeping()
		self.assertEqual(frappe.db.get_value(SUGGESTION, name, "status"), "Ready")

	def test_recent_card_is_left_alone(self):
		name = self._suggestion(status="Shown", seen=1, shown_at=now_datetime())
		ps.daily_housekeeping()
		self.assertEqual(frappe.db.get_value(SUGGESTION, name, "status"), "Shown")
