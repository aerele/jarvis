"""Tests for Phase 4 of chat preference suggestions: retiring old chat-pattern
questions (the ``retired`` flag, its patch and the list/count filters), the admin
Personalisation Settings keys for the in-chat card, and each user's own
"Suggest preferences in chat" switch. Also: Behavioural Learning no longer creates
Personalise questions (cap 0 everywhere, no patch that resets an admin's cap).
"""

from __future__ import annotations

import json
from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import personalise_api, preferences_api
from jarvis.learning import preference_suggest as ps
from jarvis.patches import v2_34_retire_chat_questions
from jarvis.tests import _singles_snapshot

QUESTION = "Jarvis Personalise Question"
SETTINGS = "Jarvis Settings"
USER_SETTINGS = "Jarvis User Settings"

USER = "prefset-user@example.com"
ADMIN = "prefset-admin@example.com"
_SETTINGS_FIELDS = (
	"chat_preference_suggestions_enabled",
	"preference_suggestion_daily_cap",
	"chat_question_mining_enabled",
	"personalise_daily_question_cap",
	"personalise_enabled",
)


def _ensure_user(email: str, roles=("Jarvis User",)) -> str:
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
	from jarvis.permissions import ensure_jarvis_user_role

	ensure_jarvis_user_role()
	have = set(frappe.get_roles(email))
	missing = [r for r in roles if r not in have]
	if missing:
		frappe.get_doc("User", email).add_roles(*missing)
	frappe.db.commit()
	return email


class PrefSettingsCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		_ensure_user(USER)
		_ensure_user(ADMIN, roles=("Jarvis User", "System Manager"))

	def setUp(self):
		frappe.set_user("Administrator")
		before = _singles_snapshot.snapshot(SETTINGS, _SETTINGS_FIELDS)
		# Registered at once, so a failure later in setUp still restores settings.
		self.addCleanup(self._restore, before)
		# The cards need Personalise on; set it so the tests do not depend on the site.
		frappe.db.set_single_value(SETTINGS, "personalise_enabled", 1, update_modified=False)
		frappe.db.commit()

	def _restore(self, before):
		frappe.set_user("Administrator")
		frappe.db.delete(QUESTION, {"user": USER})
		frappe.db.delete(USER_SETTINGS, {"user": USER})
		_singles_snapshot.restore(SETTINGS, before)
		frappe.db.commit()

	def _retire(self, *names):
		"""Run the patch's update on these rows only: never the site's real questions."""
		v2_34_retire_chat_questions.retire_open_chat_questions(list(names))

	def _question(self, origin, status):
		doc = frappe.get_doc(
			{
				"doctype": QUESTION,
				"user": USER,
				"question": f"{origin} {status}?",
				"origin": origin,
				"status": status,
			}
		)
		with mock.patch("jarvis.learning.questions._publish_question_event", create=True):
			doc.insert(ignore_permissions=True)
		frappe.db.commit()
		return doc.name


class TestRetireChatQuestions(PrefSettingsCase):
	def test_patch_retires_only_open_chat_questions(self):
		open_chat = self._question("From your chat patterns", "Unanswered")
		ignored_chat = self._question("From your chat patterns", "Ignored")
		answered_chat = self._question("From your chat patterns", "Answered")
		learning = self._question("Behavioural Learning", "Unanswered")
		self._retire(open_chat, ignored_chat, answered_chat, learning)
		retired = {
			n: frappe.db.get_value(QUESTION, n, "retired")
			for n in (open_chat, ignored_chat, answered_chat, learning)
		}
		self.assertEqual(retired, {open_chat: 1, ignored_chat: 1, answered_chat: 0, learning: 0})
		# Status is untouched: retired is not Deleted.
		self.assertEqual(frappe.db.get_value(QUESTION, open_chat, "status"), "Unanswered")

	def test_retired_questions_are_hidden_from_lists_and_counts(self):
		chat = self._question("From your chat patterns", "Unanswered")
		keep = self._question("Behavioural Learning", "Unanswered")
		self._retire(chat, keep)
		frappe.set_user(USER)
		page = personalise_api.list_questions_page(status="Unanswered")
		self.assertEqual([r["name"] for r in page["rows"]], [keep])
		self.assertEqual(page["total"], 1)
		caps = personalise_api.get_skills_area_caps()
		self.assertEqual(caps["unanswered_count"], 1)
		self.assertEqual(caps["questions_total"], 1)


class TestOrgQuestions(PrefSettingsCase):
	def test_origins_filter_lists_only_org_and_reviewer_questions(self):
		org = self._question("From your organisation", "Unanswered")
		reviewer = self._question("From your reviewer", "Unanswered")
		self._question("Behavioural Learning", "Unanswered")
		frappe.set_user(USER)
		page = personalise_api.list_questions_page(
			status="Unanswered", origins="From your organisation,From your reviewer"
		)
		self.assertEqual({r["name"] for r in page["rows"]}, {org, reviewer})

	def test_unknown_origin_is_refused(self):
		frappe.set_user(USER)
		with self.assertRaises(frappe.ValidationError):
			personalise_api.list_questions_page(origins="Anything")


class TestAdminSettings(PrefSettingsCase):
	def test_read_and_write_suggestion_settings(self):
		frappe.set_user(ADMIN)
		out = personalise_api.set_personalisation_settings(
			{"chat_preference_suggestions_enabled": 0, "preference_suggestion_daily_cap": 3}
		)
		self.assertFalse(out["chat_preference_suggestions_enabled"])
		self.assertEqual(out["preference_suggestion_daily_cap"], 3)
		self.assertEqual(ps.daily_cap(), 3)

	def test_daily_cap_bounds(self):
		frappe.set_user(ADMIN)
		for bad in (-1, 11, "lots"):
			with self.assertRaises(frappe.ValidationError):
				personalise_api.set_personalisation_settings({"preference_suggestion_daily_cap": bad})

	def test_non_admin_cannot_change_settings(self):
		frappe.set_user(USER)
		with self.assertRaises(frappe.PermissionError):
			personalise_api.set_personalisation_settings({"preference_suggestion_daily_cap": 5})


class TestUserSwitch(PrefSettingsCase):
	def test_defaults_on_without_a_settings_row(self):
		frappe.db.delete(USER_SETTINGS, {"user": USER})
		self.assertTrue(ps.user_enabled(USER))
		frappe.set_user(USER)
		self.assertTrue(preferences_api.list_my_preferences()["suggest_preferences"])

	def test_user_can_turn_cards_off_and_on(self):
		frappe.set_user(USER)
		self.assertFalse(preferences_api.set_suggest_preferences(0)["suggest_preferences"])
		self.assertFalse(ps.user_enabled(USER))
		self.assertFalse(preferences_api.list_my_preferences()["suggest_preferences"])
		self.assertTrue(preferences_api.set_suggest_preferences(1)["suggest_preferences"])
		self.assertTrue(ps.user_enabled(USER))

	def test_switched_off_user_gets_no_card(self):
		# Site gates on, so only the user's own switch can stop the offer.
		frappe.db.set_single_value(SETTINGS, "chat_preference_suggestions_enabled", 1, update_modified=False)
		frappe.db.set_single_value(SETTINGS, "preference_suggestion_daily_cap", 1, update_modified=False)
		self.assertTrue(ps._enabled())
		self.assertGreater(ps.daily_cap(), 0)
		frappe.set_user(USER)
		preferences_api.set_suggest_preferences(0)
		frappe.set_user("Administrator")
		# The very first gate refuses, before any conversation lookup.
		with mock.patch.object(frappe.db, "get_value", wraps=frappe.db.get_value) as gv:
			self.assertIsNone(ps._maybe_offer("no-such-conversation", USER))
		self.assertFalse(any(c.args and c.args[0] == "Jarvis Conversation" for c in gv.call_args_list))

	def test_page_knows_when_the_admin_turned_cards_off(self):
		frappe.db.set_single_value(SETTINGS, "chat_preference_suggestions_enabled", 1, update_modified=False)
		frappe.db.set_single_value(SETTINGS, "chat_question_mining_enabled", 1, update_modified=False)
		frappe.db.set_single_value(SETTINGS, "preference_suggestion_daily_cap", 1, update_modified=False)
		frappe.set_user(USER)
		self.assertTrue(preferences_api.list_my_preferences()["suggestions_site_enabled"])
		for field, off in (
			("chat_preference_suggestions_enabled", 0),
			("chat_question_mining_enabled", 0),
			("preference_suggestion_daily_cap", 0),
		):
			frappe.db.set_single_value(SETTINGS, field, off, update_modified=False)
			self.assertFalse(preferences_api.list_my_preferences()["suggestions_site_enabled"], field)
			frappe.db.set_single_value(SETTINGS, field, 1, update_modified=False)


class TestLearningQuestionsOff(FrappeTestCase):
	"""Behavioural Learning findings no longer become Personalise questions: no
	screen shows them. Review item: new sites must not keep the old cap of 5, and
	no patch may reset a cap an admin set."""

	FIELDS = ("personalise_daily_question_cap",)
	JLP = "Jarvis Learned Pattern"
	PFX = "prefset-lq"

	def setUp(self):
		frappe.set_user("Administrator")
		self._snap = _singles_snapshot.snapshot(SETTINGS, self.FIELDS)

	def tearDown(self):
		frappe.set_user("Administrator")
		_singles_snapshot.restore(SETTINGS, self._snap)
		frappe.db.commit()

	def _drop_cap_row(self):
		frappe.db.sql(
			"delete from tabSingles where doctype=%s and field='personalise_daily_question_cap'", (SETTINGS,)
		)

	def test_learning_questions_off_by_default(self):
		from jarvis.learning import questions

		self._drop_cap_row()
		self.assertEqual(questions._daily_cap(), 0)

	def test_new_site_defaults_are_zero(self):
		"""The JSON default, the migrate seeder and the admin read all say 0, so a
		new site never gets the old cap of 5."""
		from jarvis.learning import roles

		meta = frappe.get_meta(SETTINGS)
		self.assertEqual(meta.get_field("personalise_daily_question_cap").default, "0")
		self.assertEqual(roles._PERSONALISE_SETTINGS_DEFAULTS["personalise_daily_question_cap"], 0)
		self._drop_cap_row()
		self.assertEqual(personalise_api.get_personalisation_settings()["daily_question_cap"], 0)

	def test_learning_questions_are_not_created_and_the_cap_is_kept(self):
		"""No screen shows learning questions, so none are created, even with a cap
		an admin set. The cap itself is never changed."""
		from jarvis.learning import questions

		frappe.db.set_single_value(SETTINGS, "personalise_daily_question_cap", 5, update_modified=False)
		prev = frappe.flags.jarvis_pattern_engine
		frappe.flags.jarvis_pattern_engine = True
		try:
			jlp = frappe.get_doc(
				{
					"doctype": self.JLP,
					"detector_id": "sell-customer-payment-terms",
					"pattern_key": f"{self.PFX}-{frappe.generate_hash(length=8)}",
					"domain": "selling",
					"pattern_statement": f"{self.PFX} hidden question probe",
					"skill_draft": "- x",
					"status": "Proposed",
					"evidence": json.dumps({"antecedent": "x", "consequent": "y"}),
				}
			).insert(ignore_permissions=True)
		finally:
			frappe.flags.jarvis_pattern_engine = prev
		self.addCleanup(frappe.db.delete, self.JLP, {"name": jlp.name})
		self.assertFalse(questions.LEARNING_QUESTIONS_SHOWN)
		self.assertEqual(questions.maybe_materialize_for_pattern(jlp.name), {"created": 0})
		self.assertEqual(questions.materialize_questions_daily()["created"], 0)
		self.assertFalse(frappe.db.exists(QUESTION, {"source_pattern": jlp.name}))
		self.assertEqual(questions._daily_cap(), 5)

	def test_no_patch_resets_the_cap(self):
		from frappe.modules.patch_handler import get_all_patches

		self.assertFalse([p for p in get_all_patches() if "stop_learning_questions" in p])
