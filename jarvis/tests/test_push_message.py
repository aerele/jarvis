"""Which realtime events push, and what the notification says (jarvis.mobile.push_message).
Pure: no site needed."""

import unittest

from jarvis.mobile.push_message import build_message, slim, wants_push


class TestWantsPush(unittest.TestCase):
	def test_only_finished_runs_macros_and_safe_cards_push(self):
		self.assertTrue(wants_push({"kind": "run:end", "conversation_id": "c1"}))
		self.assertTrue(wants_push({"kind": "macro:done", "status": "failed"}))
		self.assertTrue(wants_push({"kind": "action:pending", "pending_card_safe": True}))
		for payload in (
			{"kind": "assistant", "delta": "hi"},
			{"kind": "run:end", "stopped": True},
			{"kind": "run:end", "origin_page": "dashboards"},
			{"kind": "macro:done", "status": "stopped"},
			{"kind": "action:pending", "pending_card_safe": "yes"},
			{"kind": "action:pending"},
		):
			self.assertFalse(wants_push(payload), payload)

	def test_slim_keeps_what_a_notification_needs(self):
		out = slim(
			{"kind": "action:pending", "conversation": "c1", "summary": "Pay", "card": {"x": 1}, "tool": ""}
		)
		self.assertEqual(out, {"kind": "action:pending", "conversation": "c1", "summary": "Pay"})


class TestBuildMessage(unittest.TestCase):
	def test_run_end_names_the_chat_and_links_to_it(self):
		msg = build_message({"kind": "run:end", "conversation": "c1"}, "Jarvis", "Revenue")
		self.assertEqual(
			msg,
			{
				"title": "Jarvis finished",
				"body": "Revenue",
				"url": "/jarvis-mobile/c/c1",
				"tag": "done:c1",
				"kind": "run:end",
			},
		)
		self.assertEqual(build_message({"kind": "run:end"}, "Ava")["body"], "Your reply is ready.")

	def test_macro_copy_matches_the_app(self):
		failed = build_message({"kind": "macro:done", "status": "failed", "macro_name": "Dunning"}, "Jarvis")
		self.assertEqual(failed["title"], "Macro failed: Dunning")
		self.assertEqual(failed["url"], "/jarvis-mobile/notifications")
		done = build_message({"kind": "macro:done", "status": "completed"}, "Jarvis")
		self.assertEqual(done["title"], "Macro finished")
		# A finished run's leftover error text is not news.
		noisy = build_message({"kind": "macro:done", "status": "completed", "error": "retry 1"}, "Jarvis")
		self.assertEqual(noisy["body"], "Open the chat to see what it found or did.")
		self.assertIsNone(build_message({"kind": "macro:done", "status": "running"}, "Jarvis"))

	def test_approval_uses_the_summary_and_never_shares_the_done_tag(self):
		msg = build_message(
			{"kind": "action:pending", "conversation": "c1", "tool": "create_invoice"}, "Jarvis"
		)
		self.assertEqual(msg["title"], "Jarvis needs your approval")
		self.assertEqual(msg["body"], "create_invoice")
		done = build_message({"kind": "run:end", "conversation": "c1"}, "Jarvis")
		self.assertEqual((msg["tag"], done["tag"]), ("approval:c1", "done:c1"))
		self.assertEqual(build_message({"kind": "action:pending"}, "Jarvis")["tag"], "approval")

	def test_long_bodies_are_clipped_on_one_line(self):
		msg = build_message({"kind": "action:pending", "summary": "a\n" * 300}, "Jarvis")
		self.assertLessEqual(len(msg["body"]), 180)
		self.assertNotIn("\n", msg["body"])
		self.assertTrue(msg["body"].endswith("…"))
