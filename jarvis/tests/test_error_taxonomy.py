"""Pure classification tests; no site, credentials, or running services needed."""

import json
import unittest
from pathlib import Path

from jarvis.chat.directive_filter import NUL_TEXT, REFUSAL_TEXT
from jarvis.chat.error_taxonomy import (
	_RULES,
	SUBSCRIPTION_LABELS,
	classify_error_text,
	headline_for,
	model_failures,
	subscription_upstream_from_error,
)
from jarvis.chat.turn_recovery import RESTART_ERROR_MESSAGE


class TestErrorTaxonomy(unittest.TestCase):
	def test_error_cases(self):
		cases = json.loads((Path(__file__).parent / "fixtures/turn_errors.json").read_text())
		for case in cases:
			with self.subTest(error=case["error"]):
				self.assertEqual(classify_error_text(case["error"]), case["code"])

	def test_the_tools_variant_is_matched_before_the_plain_empty_reply(self):
		# Specific causes that also name an empty reply are pinned by the fixture cases.
		codes = [code for code, _, _ in _RULES]
		self.assertLess(codes.index("empty-reply-tools"), codes.index("empty-reply"))

	def test_session_rules_sit_right_after_internal_and_before_every_rule_their_text_could_match(self):
		# The gateway wrapper says INVALID_REQUEST and a role-profile key can carry words like
		# billing, quota, forbidden or rate-limit-timeout. Reordering would show those chats a
		# different error, and the shared fixture pins the texts.
		codes = [code for code, _, _ in _RULES]
		self.assertEqual(codes.index("session-archived"), codes.index("internal") + 1)
		self.assertEqual(codes.index("session-ended"), codes.index("session-archived") + 1)
		for earlier in ("session-archived", "session-ended"):
			for later in ("billing", "quota", "rate-limit", "timeout", "permission", "invalid-request"):
				self.assertLess(codes.index(earlier), codes.index(later), f"{earlier} before {later}")

	def test_directive_refused_has_its_own_rule_after_the_session_rules(self):
		# F-Q8: the fixed refusal texts get a headline of their own, not the generic internal one.
		codes = [code for code, _, _ in _RULES]
		self.assertIn("directive_refused", codes)
		self.assertGreater(codes.index("directive_refused"), codes.index("session-ended"))
		for text in (REFUSAL_TEXT, NUL_TEXT):
			self.assertEqual(headline_for(text), "Message has a blocked part")

	def test_the_restart_error_the_server_writes_gets_the_restarted_rule(self):
		# The PWA and desk show the restart copy and Resend only when this rule matches.
		self.assertEqual(classify_error_text(RESTART_ERROR_MESSAGE), "restarted")

	def test_the_update_and_restart_copy_names_no_product(self):
		# Catches a renamed (white-labelled) site showing "Jarvis" in the messages a customer sees
		# during an image update: the cut answer, the cancelled queued message, the skipped trigger.
		from jarvis.chat import pump
		from jarvis.triggers import llm_action

		for text in (RESTART_ERROR_MESSAGE, pump._HOLD_AGE_OUT_REASON, llm_action.HOLD_SKIPPED_MESSAGE):
			self.assertNotIn("jarvis", text.lower())

	def test_structured_error(self):
		self.assertEqual(classify_error_text({"error": {"type": "overloaded_error"}}), "service-unavailable")

	def test_headline_is_the_matched_rules_own(self):
		# For callers that must say why something failed away from the chat: the same
		# words the chat shows, never the payload.
		headline = headline_for({"error": {"type": "overloaded_error"}})
		self.assertTrue(headline)
		self.assertNotIn("{", headline)
		self.assertEqual(headline, headline_for('{"error": {"type": "overloaded_error"}}'))

	def test_text_no_rule_recognises_has_no_headline(self):
		self.assertIsNone(headline_for("zzz qqq"))
		self.assertIsNone(headline_for(""))
		self.assertIsNone(headline_for(None))


class TestSubscriptionExpiredRule(unittest.TestCase):
	def _upstream_cases(self):
		return json.loads(
			(Path(__file__).parent / "fixtures/subscription_upstreams.json").read_text(encoding="utf-8")
		)

	def test_rule_sits_before_models_exhausted_and_authentication(self):
		codes = [code for code, _, _ in _RULES]
		self.assertIn("subscription-expired", codes)
		self.assertLess(codes.index("subscription-expired"), codes.index("models-exhausted"))
		self.assertLess(codes.index("subscription-expired"), codes.index("authentication"))

	def test_prod_string_and_all_models_failed_form(self):
		cases = self._upstream_cases()
		self.assertEqual(classify_error_text(cases[0]["error"]), "subscription-expired")
		self.assertEqual(classify_error_text(cases[1]["error"]), "subscription-expired")

	def test_non_subscription_sign_in_failures_are_not_subscription_expired(self):
		self.assertEqual(
			classify_error_text("OpenAI API error: 401 Unauthorized. Incorrect API key provided: sk-xxxx"),
			"authentication",
		)
		self.assertEqual(
			classify_error_text("MCP connector google_drive failed: invalid_grant"), "connector-auth"
		)
		self.assertEqual(
			classify_error_text(
				"All models failed: Anthropic 401 Unauthorized; OpenAI 503 Service Unavailable"
			),
			"models-exhausted",
		)

	def test_upstream_fixtures_match_the_js_side(self):
		for case in self._upstream_cases():
			with self.subTest(error=case["error"][:60]):
				self.assertEqual(subscription_upstream_from_error(case["error"]), case["upstream"])

	def test_labels_are_the_apps_own(self):
		self.assertEqual(
			SUBSCRIPTION_LABELS,
			{"openai": "OpenAI", "anthropic": "Anthropic", "xai": "xAI Grok", "kimi": "Kimi (Moonshot)"},
		)

	def test_headline_for_fills_the_provider_and_never_leaks_the_placeholder(self):
		cases = self._upstream_cases()
		self.assertEqual(headline_for(cases[0]["error"]), "OpenAI sign-in expired")
		self.assertEqual(headline_for(cases[5]["error"]), "Kimi (Moonshot) sign-in expired")
		# A strong signal that names no upstream still has no placeholder in it.
		self.assertEqual(headline_for("auth_unavailable: unauthorized"), "Sign-in expired")


class TestFailoverHeadline(unittest.TestCase):
	def test_a_failover_with_one_cause_is_named_by_that_cause(self):
		limit = (
			"All models failed (2): openai/gpt-6.2-sol: Provider openai is in cooldown (rate_limit) | "
			"openai/gpt-5.6-terra: 429: You have hit your ChatGPT usage limit (plus plan). "
			"Try again in ~29 min. (rate_limit) | usage_limit_reached"
		)
		self.assertEqual(headline_for(limit), "AI provider usage limit reached")


class TestModelFailures(unittest.TestCase):
	"""One cause per model of a failover error; the JS side reads the same fixture."""

	def test_fixture_cases(self):
		cases = json.loads((Path(__file__).parent / "fixtures/model_failures.json").read_text())
		for case in cases:
			with self.subTest(error=case["error"][:60]):
				self.assertEqual(model_failures(case["error"]), case["models"])

	def test_a_usage_cap_behind_a_429_is_quota_not_rate_limit(self):
		text = "429 cooling down (last error: usage_limit_reached: The usage limit has been reached)"
		self.assertEqual(classify_error_text(text), "quota")
		self.assertEqual(classify_error_text("429 Too Many Requests"), "rate-limit")
