"""Tests for the daily chat-transcript habit miner
(``jarvis.learning.chat_mining``): gating, candidate selection + exclusions,
transcript reconstruction, the guardrails (closed type list, owner-quote
verification, testing-chat filter), and evidence -> ``Jarvis Preference
Suggestion`` promotion (3 distinct days, or one explicit instruction), plus the
failure/watermark contract.

The mining LLM boundary is ``jarvis.chat.voice.openrouter_complete``; it is
always mocked.
"""

from __future__ import annotations

import contextlib
from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, add_to_date, now_datetime

from jarvis.learning import chat_mining
from jarvis.permissions import JARVIS_USER_ROLE, ensure_jarvis_user_role
from jarvis.tests import _singles_snapshot

CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
QUESTION = "Jarvis Personalise Question"
JLP = "Jarvis Learned Pattern"
SETTINGS = "Jarvis Settings"
MACRO_RUN = "Jarvis Macro Run"
PREFERENCE = "Jarvis User Preference"
SUGGESTION = "Jarvis Preference Suggestion"

USER_A = "chatmine-a@example.com"
USER_B = "chatmine-b@example.com"

_SETTINGS_FIELDS = (
	"chat_question_mining_enabled",
	"personalise_enabled",
	"personalise_daily_question_cap",
	"chat_preference_suggestions_enabled",
	"preference_suggestion_daily_cap",
	"chat_mining_watermark",
	"chat_mining_last_run_at",
	"chat_mining_last_run_status",
)

PDF_ASK = "Can you send me the sales report as PDF please"


def _ensure_user(email: str) -> str:
	if not frappe.db.exists("User", email):
		u = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"send_welcome_email": 0,
				"enabled": 1,
				"user_type": "System User",
			}
		)
		u.flags.ignore_permissions = True
		u.insert(ignore_permissions=True)
	ensure_jarvis_user_role()
	frappe.get_doc("User", email).add_roles(JARVIS_USER_ROLE)
	frappe.clear_cache(user=email)
	frappe.db.commit()
	return email


@contextlib.contextmanager
def _mock_llm(result):
	"""Patch the mining completion boundary (the one-shot on the customer's own
	chat model, ``chat_mining._complete``). ``result``: a JSON str return value,
	or an Exception / list side_effect."""
	kwargs = {"side_effect": result} if isinstance(result, (Exception, list)) else {"return_value": result}
	with mock.patch("jarvis.learning.chat_mining._complete", **kwargs) as m:
		yield m


def _items_json(*items) -> str:
	return frappe.as_json(list(items))


def _item(
	pref_type="report_format", value="pdf", quote="report as PDF", conversation=1, explicit=False
) -> dict:
	return {
		"pref_type": pref_type,
		"value": value,
		"quote": quote,
		"conversation": conversation,
		"explicit": explicit,
	}


class ChatMiningTestCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		_ensure_user(USER_A)
		_ensure_user(USER_B)

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		# Exact snapshot: an absent NULL=ON row must come back absent, not as 0.
		self._settings_before = _singles_snapshot.snapshot(SETTINGS, _SETTINGS_FIELDS)
		self._set(
			chat_question_mining_enabled=1,
			personalise_enabled=1,
			chat_preference_suggestions_enabled=1,
			preference_suggestion_daily_cap=1,
		)
		# Watermark well before the fixtures (some are back-dated a few days).
		self._set_watermark(add_days(now_datetime(), -10))

	def tearDown(self):
		frappe.set_user("Administrator")
		# The miner commits mid-run, so FrappeTestCase rollback cannot undo it.
		frappe.db.delete(MSG, {"conversation": ["in", self._conv_names()]})
		frappe.db.delete(MACRO_RUN, {"conversation": ["in", self._conv_names()]})
		for dt in (SUGGESTION, PREFERENCE, QUESTION):
			frappe.db.delete(dt, {"user": ["in", [USER_A, USER_B]]})
		frappe.db.delete(CONV, {"owner": ["in", [USER_A, USER_B, "Administrator"]], "title": "mine test"})
		_singles_snapshot.restore(SETTINGS, self._settings_before)
		frappe.db.commit()
		super().tearDown()

	# -- fixtures ----------------------------------------------------------- #
	def _set(self, **fields):
		for k, v in fields.items():
			frappe.db.set_single_value(SETTINGS, k, v, update_modified=False)
		frappe.db.commit()

	def _set_watermark(self, dt):
		frappe.db.set_single_value(SETTINGS, "chat_mining_watermark", dt, update_modified=False)
		frappe.db.commit()

	def _conv_names(self):
		return frappe.get_all(CONV, filters={"title": "mine test"}, pluck="name") or [""]

	def _conversation(self, owner, file_box=0) -> str:
		prev = frappe.session.user
		frappe.set_user(owner if owner != "Administrator" else "Administrator")
		try:
			doc = frappe.get_doc({"doctype": CONV, "title": "mine test"})
			doc.insert(ignore_permissions=True)
		finally:
			frappe.set_user(prev)
		if file_box:
			frappe.db.set_value(CONV, doc.name, "file_box", 1, update_modified=False)
		frappe.db.commit()
		return doc.name

	def _msg(
		self, conversation, seq, role, content, sender=None, days_ago=0, hidden=0, error=None, streaming=0
	):
		"""Insert a message. ``sender`` (default: the conversation owner for user
		rows) becomes the row's ``owner``, as Frappe stamps it for a real send.
		``days_ago`` back-dates ``creation``."""
		doc = frappe.get_doc(
			{
				"doctype": MSG,
				"conversation": conversation,
				"seq": seq,
				"role": role,
				"content": content,
				"hidden": hidden,
				"error": error,
				"streaming": streaming,
			}
		)
		doc.flags.ignore_permissions = True
		doc.insert(ignore_permissions=True)
		owner = sender or (
			frappe.db.get_value(CONV, conversation, "owner") if role == "user" else "Administrator"
		)
		fields = {"owner": owner}
		if days_ago:
			fields["creation"] = add_to_date(now_datetime(), days=-days_ago)
		frappe.db.set_value(MSG, doc.name, fields, update_modified=False)
		frappe.db.commit()
		return doc

	def _pdf_conv(self, owner=USER_A, days_ago=0, text=PDF_ASK) -> str:
		conv = self._conversation(owner)
		self._msg(conv, 1, "user", text, days_ago=days_ago)
		self._msg(conv, 2, "assistant", "Here is the report as a PDF.", days_ago=days_ago)
		return conv

	def _run(self):
		"""Run the worker over THIS test's conversations only: a dev site's real
		chats in the window must never be mined (or crowd ours out of the batch
		caps)."""
		real = chat_mining._candidate_conversations
		mine = set(self._conv_names())

		def scoped(watermark, cutoff):
			return [c for c in real(watermark, cutoff) if c.name in mine]

		frappe.set_user("Administrator")
		with mock.patch.object(chat_mining, "_candidate_conversations", side_effect=scoped):
			chat_mining._process_all()
		frappe.set_user("Administrator")

	def _suggestions(self, user=USER_A):
		return frappe.get_all(
			SUGGESTION,
			filters={"user": user},
			fields=["name", "pref_type", "value", "status", "explicit", "replaces_value", "next_eligible_at"],
		)

	def _evidence(self, suggestion):
		return frappe.get_doc(SUGGESTION, suggestion).evidence


# --------------------------------------------------------------------------- #
# gating
# --------------------------------------------------------------------------- #
class TestChatMiningGates(ChatMiningTestCase):
	def test_disabled_mining_flag_skips_enqueue(self):
		self._set(chat_question_mining_enabled=0)
		self._pdf_conv()
		with mock.patch.object(chat_mining, "_enqueue") as enq:
			chat_mining.process_daily()
		enq.assert_not_called()

	def test_personalise_master_toggle_off_skips_enqueue(self):
		self._set(personalise_enabled=0)
		self._pdf_conv()
		with mock.patch.object(chat_mining, "_enqueue") as enq:
			chat_mining.process_daily()
		enq.assert_not_called()

	def test_cards_off_skips_enqueue(self):
		"""Habits are only used by the cards: with cards off, no chat is read."""
		self._set(chat_preference_suggestions_enabled=0)
		self._pdf_conv()
		with mock.patch.object(chat_mining, "_enqueue") as enq:
			chat_mining.process_daily()
		enq.assert_not_called()

	def test_daily_card_cap_zero_skips_enqueue(self):
		self._set(preference_suggestion_daily_cap=0)
		self._pdf_conv()
		with mock.patch.object(chat_mining, "_enqueue") as enq:
			chat_mining.process_daily()
		enq.assert_not_called()

	def test_worker_skips_when_cards_turned_off_after_enqueue(self):
		self._pdf_conv()
		self._set(chat_preference_suggestions_enabled=0)
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		m.assert_not_called()
		self.assertTrue(
			frappe.db.get_single_value(SETTINGS, "chat_mining_last_run_status").startswith("skipped:")
		)

	def test_site_config_kill_switch_skips_enqueue(self):
		self._pdf_conv()
		with (
			mock.patch.dict(frappe.conf, {"jarvis_chat_mining_disabled": 1}),
			mock.patch.object(chat_mining, "_enqueue") as enq,
		):
			chat_mining.process_daily()
		enq.assert_not_called()

	def test_no_new_activity_skips_enqueue(self):
		# Watermark ahead of everything -> nothing new.
		self._pdf_conv()
		self._set_watermark(add_days(now_datetime(), 1))
		with mock.patch.object(chat_mining, "_enqueue") as enq:
			chat_mining.process_daily()
		enq.assert_not_called()

	def test_enqueues_when_active_and_enabled(self):
		self._pdf_conv()
		with mock.patch.object(chat_mining, "_enqueue") as enq:
			chat_mining.process_daily()
		enq.assert_called_once()


# --------------------------------------------------------------------------- #
# evidence -> suggestions
# --------------------------------------------------------------------------- #
class TestChatMiningEvidence(ChatMiningTestCase):
	def test_records_evidence_for_the_owner_only(self):
		conv = self._pdf_conv()
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		self.assertEqual(m.call_count, 1)
		sugg = self._suggestions()
		self.assertEqual(len(sugg), 1)
		self.assertEqual(
			(sugg[0].pref_type, sugg[0].value, sugg[0].status), ("report_format", "pdf", "Collecting")
		)
		ev = self._evidence(sugg[0].name)
		self.assertEqual([(e.conversation, e.quote) for e in ev], [(conv, "report as PDF")])
		self.assertEqual(self._suggestions(USER_B), [])

	def test_no_question_or_learned_pattern_is_created(self):
		self._pdf_conv()
		with _mock_llm(_items_json(_item())):
			self._run()
		self.assertEqual(frappe.db.count(QUESTION, {"user": USER_A}), 0)
		self.assertEqual(frappe.db.count(JLP, {"detector_id": chat_mining.DETECTOR_ID}), 0)

	def test_three_distinct_days_make_it_ready(self):
		for d in (3, 2, 1):
			self._pdf_conv(days_ago=d)
		with _mock_llm(_items_json(*[_item(conversation=i) for i in (1, 2, 3)])):
			self._run()
		sugg = self._suggestions()[0]
		self.assertEqual(sugg.status, "Ready")
		self.assertIsNotNone(sugg.next_eligible_at)
		self.assertEqual(len(self._evidence(sugg.name)), 3)

	def test_three_conversations_same_day_stay_collecting(self):
		for _ in range(3):
			self._pdf_conv()
		with _mock_llm(_items_json(*[_item(conversation=i) for i in (1, 2, 3)])):
			self._run()
		self.assertEqual(self._suggestions()[0].status, "Collecting")

	def test_explicit_instruction_is_ready_at_once(self):
		self._pdf_conv(text="From now on always send reports as PDF")
		with _mock_llm(_items_json(_item(quote="always send reports as PDF", explicit=True))):
			self._run()
		sugg = self._suggestions()[0]
		self.assertEqual(sugg.status, "Ready")
		self.assertTrue(sugg.explicit)

	def test_same_conversation_counts_once_across_runs(self):
		self._pdf_conv()
		with _mock_llm(_items_json(_item())):
			self._run()
		self._set_watermark(add_days(now_datetime(), -10))
		with _mock_llm(_items_json(_item())):
			self._run()
		self.assertEqual(len(self._evidence(self._suggestions()[0].name)), 1)

	def test_declined_suggestion_never_collects_again(self):
		frappe.get_doc(
			{
				"doctype": SUGGESTION,
				"user": USER_A,
				"pref_type": "report_format",
				"value": "pdf",
				"status": "Declined",
			}
		).insert(ignore_permissions=True)
		self._pdf_conv()
		with _mock_llm(_items_json(_item())):
			self._run()
		sugg = self._suggestions()[0]
		self.assertEqual(sugg.status, "Declined")
		self.assertEqual(len(self._evidence(sugg.name)), 0)

	def test_already_saved_preference_is_skipped(self):
		from jarvis.chat import preferences

		preferences.save_preference(USER_A, "report_format", "pdf")
		self._pdf_conv()
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		self.assertEqual(self._suggestions(), [])
		# ...and the model is told it is already saved.
		self.assertIn("report_format: pdf", m.call_args.args[0][1]["content"])

	def test_replaces_value_is_recorded(self):
		from jarvis.chat import preferences

		preferences.save_preference(USER_A, "report_format", "excel")
		self._pdf_conv(text="From now on always send reports as PDF")
		with _mock_llm(_items_json(_item(quote="always send reports as PDF", explicit=True))):
			self._run()
		sugg = [s for s in self._suggestions() if s.value == "pdf"][0]
		self.assertEqual(sugg.status, "Ready")
		self.assertEqual(sugg.replaces_value, "excel")

	def test_replaced_preference_needs_three_days_again(self):
		"""An Accepted suggestion that was explicit, then replaced, must not come
		back Ready on one ordinary mention."""
		from jarvis.chat import preferences

		self._pdf_conv(text="From now on always send reports as PDF")
		with _mock_llm(_items_json(_item(quote="always send reports as PDF", explicit=True))):
			self._run()
		sugg = [s for s in self._suggestions() if s.value == "pdf"][0]
		frappe.db.set_value(SUGGESTION, sugg.name, "status", "Accepted", update_modified=False)
		preferences.save_preference(USER_A, "report_format", "excel")
		frappe.db.commit()

		self._pdf_conv()
		with _mock_llm(_items_json(_item())):
			self._run()
		doc = frappe.get_doc(SUGGESTION, sugg.name)
		self.assertEqual(doc.status, "Collecting")
		self.assertEqual(doc.explicit, 0)
		self.assertEqual(len(doc.evidence), 1)

	def test_two_owners_get_separate_suggestions(self):
		self._pdf_conv(USER_A)
		self._pdf_conv(USER_B)
		with _mock_llm(_items_json(_item())):
			self._run()
		self.assertEqual(len(self._suggestions(USER_A)), 1)
		self.assertEqual(len(self._suggestions(USER_B)), 1)


# --------------------------------------------------------------------------- #
# guardrails
# --------------------------------------------------------------------------- #
class TestChatMiningGuardrails(ChatMiningTestCase):
	def test_off_list_type_or_value_is_dropped(self):
		self._pdf_conv(text="Net 45 for ABC Traders, and send the report as docx")
		with _mock_llm(
			_items_json(
				_item(pref_type="payment_terms", value="net45", quote="Net 45 for ABC Traders"),
				_item(value="docx", quote="report as docx"),
			)
		):
			self._run()
		self.assertEqual(self._suggestions(), [])

	def test_hallucinated_quote_is_dropped(self):
		self._pdf_conv(text="What were total sales last month?")
		with _mock_llm(_items_json(_item(quote="always send PDF"))):
			self._run()
		self.assertEqual(self._suggestions(), [])

	def test_quote_from_jarvis_is_dropped(self):
		conv = self._conversation(USER_A)
		self._msg(conv, 1, "user", "Show me sales for March")
		self._msg(conv, 2, "assistant", "Shall I send the report as PDF?")
		with _mock_llm(_items_json(_item(quote="report as PDF"))):
			self._run()
		self.assertEqual(self._suggestions(), [])

	def test_quote_from_a_colleague_in_a_shared_chat_is_dropped(self):
		conv = self._conversation(USER_A)
		self._msg(conv, 1, "user", "Show me sales for March")
		self._msg(conv, 2, "user", PDF_ASK, sender=USER_B)
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		self.assertEqual(self._suggestions(USER_A), [])
		self.assertEqual(self._suggestions(USER_B), [])
		self.assertIn("Colleague: " + PDF_ASK, m.call_args.args[0][1]["content"])

	def test_single_word_quote_is_dropped(self):
		"""A lone common word is in almost every message: it proves nothing."""
		self._pdf_conv()
		with _mock_llm(_items_json(_item(quote="report"))):
			self._run()
		self.assertEqual(self._suggestions(), [])
		self.assertIn(
			"1 item(s) rejected", frappe.db.get_single_value(SETTINGS, "chat_mining_last_run_status")
		)

	def test_quote_must_match_whole_words(self):
		self._pdf_conv(text="Show the reports as PDFs for March")
		with _mock_llm(_items_json(_item(quote="ports as PDF"))):
			self._run()
		self.assertEqual(self._suggestions(), [])

	def test_wrong_conversation_index_is_dropped(self):
		self._pdf_conv()
		with _mock_llm(_items_json(_item(conversation=2), _item(conversation="1"))):
			self._run()
		self.assertEqual(self._suggestions(), [])

	def test_testing_chat_is_skipped_without_an_llm_call(self):
		self._pdf_conv(text="just testing the PDF export, send the report as PDF")
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		m.assert_not_called()
		self.assertEqual(self._suggestions(), [])
		self.assertIn(
			"skipped as testing", frappe.db.get_single_value(SETTINGS, "chat_mining_last_run_status")
		)

	def test_business_word_test_is_not_skipped(self):
		self._pdf_conv(text="Show quality inspection test results as a chart")
		with _mock_llm(
			_items_json(_item(pref_type="data_view", value="chart", quote="results as a chart"))
		) as m:
			self._run()
		m.assert_called_once()
		self.assertEqual(self._suggestions()[0].value, "chart")

	def test_int_list_size_is_accepted(self):
		self._pdf_conv(text="show me the top 20 customers")
		with _mock_llm(_items_json(_item(pref_type="list_size", value=20, quote="top 20 customers"))):
			self._run()
		self.assertEqual(self._suggestions()[0].value, "20")

	def test_malformed_items_skipped_valid_kept(self):
		self._pdf_conv()
		with _mock_llm(frappe.as_json(["not-a-dict", {"pref_type": 1}, _item()])):
			self._run()
		self.assertEqual(len(self._suggestions()), 1)

	def test_prompt_lists_the_allowed_types(self):
		self._pdf_conv()
		with _mock_llm(_items_json()) as m:
			self._run()
		system = m.call_args.args[0][0]["content"]
		self.assertIn("report_format: pdf | excel | csv | inline", system)
		self.assertIn("NEVER output business facts", system)


# --------------------------------------------------------------------------- #
# selection + transcript
# --------------------------------------------------------------------------- #
class TestChatMiningExclusions(ChatMiningTestCase):
	def _suggest_preferences(self, user, on):
		"""Set the user's own "Suggest preferences" switch; restored on cleanup."""
		US = "Jarvis User Settings"
		existed = frappe.db.exists(US, user)
		before = frappe.db.get_value(US, user, "suggest_preferences") if existed else None
		if not existed:
			frappe.get_doc({"doctype": US, "user": user}).insert(ignore_permissions=True)
		frappe.db.set_value(US, user, "suggest_preferences", 1 if on else 0, update_modified=False)
		frappe.db.commit()

		def restore():
			if existed:
				frappe.db.set_value(US, user, "suggest_preferences", before, update_modified=False)
			else:
				frappe.db.delete(US, {"user": user})
			frappe.db.commit()

		self.addCleanup(restore)

	def test_user_switched_off_is_never_sent_to_the_model(self):
		self._suggest_preferences(USER_A, False)
		self._pdf_conv(USER_A)
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		m.assert_not_called()
		self.assertEqual(self._suggestions(USER_A), [])

	def test_switched_off_user_is_dropped_but_others_are_mined(self):
		self._suggest_preferences(USER_A, False)
		conv_a = self._pdf_conv(USER_A)
		self._pdf_conv(USER_B)
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		self.assertEqual(m.call_count, 1)
		self.assertNotIn(conv_a, str(m.call_args))  # A's chat never reached the model
		self.assertEqual(self._suggestions(USER_A), [])
		self.assertEqual(len(self._suggestions(USER_B)), 1)

	def test_switched_off_chats_are_not_mined_after_turning_back_on(self):
		"""The watermark moves past the chats made while the switch was off."""
		self._suggest_preferences(USER_A, False)
		self._pdf_conv(USER_A)
		with _mock_llm(_items_json(_item())):
			self._run()
		self._suggest_preferences(USER_A, True)
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		m.assert_not_called()

	def test_switch_on_or_no_settings_row_is_mined(self):
		self._suggest_preferences(USER_A, True)
		self._pdf_conv(USER_A)
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		self.assertEqual(m.call_count, 1)

	def test_file_box_conversation_excluded(self):
		conv = self._conversation(USER_A, file_box=1)
		self._msg(conv, 1, "user", PDF_ASK)
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		m.assert_not_called()

	def test_administrator_owned_conversation_excluded(self):
		conv = self._conversation("Administrator")
		self._msg(conv, 1, "user", PDF_ASK)
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		m.assert_not_called()

	def test_macro_run_conversation_excluded(self):
		conv = self._pdf_conv()
		mr = frappe.get_doc({"doctype": MACRO_RUN, "conversation": conv})
		mr.flags.ignore_permissions = True
		mr.insert(ignore_permissions=True)
		frappe.db.commit()
		with _mock_llm(_items_json(_item())) as m:
			self._run()
		m.assert_not_called()

	def test_transcript_strips_tool_hidden_errored_and_ask_fences(self):
		conv = self._conversation(USER_A)
		self._msg(conv, 1, "user", PDF_ASK)
		self._msg(conv, 2, "tool", "TOOLSECRET payload that must not be mined")
		self._msg(conv, 3, "user", "[System] internal scaffold that must be dropped")
		self._msg(conv, 4, "assistant", 'Sure.\n```jarvis-ask\n{"q":"ASKSECRET?"}\n```')
		self._msg(conv, 5, "assistant", "Half a message", streaming=1)
		self._msg(conv, 6, "user", "Broken turn", error="boom")
		with _mock_llm(_items_json()) as m:
			self._run()
		prompt = m.call_args.args[0][1]["content"]
		self.assertIn("User: " + PDF_ASK, prompt)
		for secret in ("TOOLSECRET", "ASKSECRET", "[System]", "Half a message", "Broken turn"):
			self.assertNotIn(secret, prompt)

	def test_transcript_is_fenced_as_untrusted(self):
		self._pdf_conv()
		with _mock_llm(_items_json()) as m:
			self._run()
		self.assertIn("<untrusted-data", m.call_args.args[0][1]["content"])


# --------------------------------------------------------------------------- #
# failure + watermark
# --------------------------------------------------------------------------- #
class TestChatMiningFailure(ChatMiningTestCase):
	def test_empty_extraction_records_nothing_but_advances(self):
		self._pdf_conv()
		with _mock_llm(_items_json()):
			self._run()
		self.assertEqual(self._suggestions(), [])
		self.assertTrue(frappe.db.get_single_value(SETTINGS, "chat_mining_last_run_status").startswith("ok:"))

	def test_llm_failure_holds_the_watermark(self):
		conv = self._pdf_conv()
		# Scope the window to THIS conversation (see the original test's note: a
		# committed sibling conversation would legitimately advance the mark).
		first_activity = frappe.db.sql(
			"SELECT MIN(creation) FROM `tabJarvis Chat Message` WHERE conversation = %s", conv
		)[0][0]
		self._set_watermark(add_to_date(first_activity, seconds=-1))
		before = frappe.db.get_single_value(SETTINGS, "chat_mining_watermark")
		with _mock_llm(frappe.ValidationError("model down")):
			self._run()
		self.assertEqual(self._suggestions(), [])
		after = frappe.db.get_single_value(SETTINGS, "chat_mining_watermark")
		self.assertEqual(str(before), str(after))
		self.assertTrue(
			frappe.db.get_single_value(SETTINGS, "chat_mining_last_run_status").startswith("partial:")
		)

	def test_evidence_write_failure_holds_the_watermark(self):
		conv = self._pdf_conv()
		first_activity = frappe.db.sql(
			"SELECT MIN(creation) FROM `tabJarvis Chat Message` WHERE conversation = %s", conv
		)[0][0]
		self._set_watermark(add_to_date(first_activity, seconds=-1))
		before = frappe.db.get_single_value(SETTINGS, "chat_mining_watermark")
		with (
			_mock_llm(_items_json(_item())),
			mock.patch.object(chat_mining, "_record_evidence", side_effect=frappe.ValidationError("boom")),
		):
			self._run()
		self.assertEqual(self._suggestions(), [])
		after = frappe.db.get_single_value(SETTINGS, "chat_mining_watermark")
		self.assertEqual(str(before), str(after))
		self.assertTrue(
			frappe.db.get_single_value(SETTINGS, "chat_mining_last_run_status").startswith("partial:")
		)

		# The next run retries the same chat and records it.
		with _mock_llm(_items_json(_item())):
			self._run()
		self.assertEqual(len(self._suggestions()), 1)


# --------------------------------------------------------------------------- #
# "Generate now" — the admin manual trigger
# --------------------------------------------------------------------------- #
class TestGenerateNow(ChatMiningTestCase):
	def test_enqueues_when_enabled_and_idle(self):
		from jarvis.chat import personalise_api

		with (
			mock.patch.object(chat_mining, "_enqueue") as enq,
			mock.patch("frappe.utils.background_jobs.is_job_enqueued", return_value=False),
		):
			res = personalise_api.generate_chat_questions_now()
		self.assertTrue(res["ok"])
		enq.assert_called_once()

	def test_refuses_when_already_running(self):
		from jarvis.chat import personalise_api

		with (
			mock.patch.object(chat_mining, "_enqueue") as enq,
			mock.patch("frappe.utils.background_jobs.is_job_enqueued", return_value=True),
		):
			res = personalise_api.generate_chat_questions_now()
		self.assertFalse(res["ok"])
		enq.assert_not_called()

	def test_refuses_when_mining_disabled(self):
		from jarvis.chat import personalise_api

		self._set(chat_question_mining_enabled=0)
		with mock.patch.object(chat_mining, "_enqueue") as enq:
			res = personalise_api.generate_chat_questions_now()
		self.assertFalse(res["ok"])
		enq.assert_not_called()

	def test_refuses_when_personalise_disabled(self):
		from jarvis.chat import personalise_api

		self._set(personalise_enabled=0)
		with mock.patch.object(chat_mining, "_enqueue") as enq:
			res = personalise_api.generate_chat_questions_now()
		self.assertFalse(res["ok"])
		enq.assert_not_called()


# --------------------------------------------------------------------------- #
# the call itself: a one-shot on the customer's own chat model
# --------------------------------------------------------------------------- #
class _FakeSession:
	def __init__(self, events):
		self.events = events
		self.created = []
		self.turns = []

	def create_session(self, label):
		self.created.append(label)
		return "skey-1"

	def stream_agent_turn(self, skey, prompt, run_id, model=None, provider=None):
		self.turns.append(
			{"skey": skey, "prompt": prompt, "run_id": run_id, "model": model, "provider": provider}
		)
		yield from self.events


class TestContainerCompletion(ChatMiningTestCase):
	def _run_complete(self, events, agent_url="ws://127.0.0.1:19000"):
		conv = self._pdf_conv()
		sess = _FakeSession(events)
		reclaim = mock.MagicMock()

		@contextlib.contextmanager
		def checkout(url):
			self.checked_out = url
			yield sess

		with (
			mock.patch("jarvis.chat.agent_session_pool.checkout", side_effect=checkout),
			mock.patch("jarvis.chat.session_lifecycle.reclaim_throwaway_session", reclaim),
			mock.patch("jarvis.chat.turn_handler._resolve_model_and_provider", return_value=("m-1", "p-1")),
			mock.patch.object(frappe, "get_single", return_value=frappe._dict(agent_url=agent_url)),
		):
			out = chat_mining._complete(
				[{"role": "system", "content": "RULES"}, {"role": "user", "content": "CHATS"}], conv
			)
		return out, sess, reclaim

	def test_runs_on_the_customers_chat_model_and_cleans_up(self):
		out, sess, reclaim = self._run_complete([{"kind": "assistant", "text": "[]"}])
		self.assertEqual(out, "[]")
		self.assertTrue(sess.created[0].startswith("jarvis-habits-"))
		turn = sess.turns[0]
		self.assertEqual(turn["prompt"], "RULES\n\nCHATS")
		self.assertEqual((turn["model"], turn["provider"]), ("m-1", "p-1"))
		self.assertIn("habits:", turn["run_id"])
		reclaim.assert_called_once()
		self.assertEqual(self.checked_out, "ws://127.0.0.1:19000")

	def test_no_reply_raises_so_the_batch_is_retried(self):
		with self.assertRaises(RuntimeError):
			self._run_complete([{"kind": "lifecycle", "phase": "error", "error": "quota"}])

	def test_not_connected_raises(self):
		with self.assertRaises(RuntimeError):
			self._run_complete([], agent_url="")

	def test_habits_sessions_are_swept_as_throwaways(self):
		from jarvis.chat.session_lifecycle import _THROWAWAY_LABEL_PREFIXES

		self.assertIn("jarvis-habits-", _THROWAWAY_LABEL_PREFIXES)
