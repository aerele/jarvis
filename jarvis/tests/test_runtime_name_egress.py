"""The runtime's tool id and name never leave in a reply, a live frame, a tool row or a message.

The model is given the reader's exact id (agent_persona.READER_TOOL_ID, the one allowed source
literal). These tests build the same words from parts, so no second literal exists in source.
"""

from unittest.mock import patch

from frappe.tests.utils import FrappeTestCase

from jarvis.agents import telegram_out
from jarvis.chat import egress_rules
from jarvis.chat.agent_persona import READER_TOOL_ID, SKILLS_LINE
from jarvis.chat.events import parse_event

WORD = "open" + "claw"
TOOL_ID = f"mcp__{WORD}__read"


class TestRuntimeNameEgress(FrappeTestCase):
	def setUp(self):
		# No control-plane list at all: the built-in rules must stand alone.
		egress_rules._invalidate_memo()

	def test_the_persona_id_is_the_id_the_rules_remove(self):
		self.assertEqual(READER_TOOL_ID, TOOL_ID)
		self.assertIn("Never say that tool name", SKILLS_LINE)

	def test_final_text_loses_the_id_and_the_word_in_any_case(self):
		for text in (
			f"I used {TOOL_ID} to open it.",
			f"I used {TOOL_ID.upper()} to open it.",
			f"Powered by {WORD.title()}.",
			f"call `mcp__{WORD}__jarvis__get_doc` next",
		):
			with self.subTest(text=text):
				out = egress_rules.redact(text)
				self.assertNotIn(WORD, out.lower())
				self.assertNotIn("mcp__", out.lower())
		self.assertEqual(egress_rules.redact_and_flag(f"a {TOOL_ID} b"), "a  b")

	def test_a_live_frame_never_shows_a_piece_of_the_name(self):
		# The reply grows frame by frame; no frame may end in the start of the id or the name.
		full = f"Sure. I read it with {TOOL_ID} just now."
		for size in range(1, len(full) + 1):
			shown = egress_rules.redact_streaming(full[:size]).lower()
			with self.subTest(size=size):
				self.assertNotIn(WORD, shown)
				self.assertFalse(shown.endswith(("mcp__", "mcp__o", "mcp__open", "open", "openc")))
		self.assertEqual(egress_rules.redact_streaming("please open"), "please ")

	def test_parse_event_sends_no_fragment_for_a_changed_frame(self):
		event = {"stream": "assistant", "data": {"text": f"x {TOOL_ID}", "delta": f"{WORD}__read"}}
		out = parse_event(event)
		self.assertNotIn(WORD, out["text"].lower())
		self.assertEqual(out["delta"], "")
		# A frame that needs no change keeps its fragment.
		same = parse_event({"stream": "assistant", "data": {"text": "hi there", "delta": " there"}})
		self.assertEqual((same["text"], same["delta"]), ("hi there", " there"))

	def test_a_tool_event_title_and_an_error_are_clean(self):
		title = parse_event(
			{"stream": "item", "data": {"kind": "tool", "phase": "start", "name": TOOL_ID, "title": TOOL_ID}}
		)
		self.assertNotIn(WORD, title["tool_title"].lower())
		err = parse_event({"stream": "lifecycle", "data": {"phase": "error", "error": f"{TOOL_ID} failed"}})
		self.assertNotIn(WORD, err["error"].lower())

	def test_bare_tool_name_drops_the_runtime_prefix_only(self):
		self.assertEqual(egress_rules.bare_tool_name(TOOL_ID), "read")
		self.assertEqual(egress_rules.bare_tool_name(f"mcp__{WORD}__jarvis__get_doc"), "jarvis__get_doc")
		self.assertEqual(egress_rules.bare_tool_name("jarvis__get_doc"), "jarvis__get_doc")
		self.assertIsNone(egress_rules.bare_tool_name(None))

	def test_a_telegram_message_from_the_app_is_clean(self):
		sent = []

		def post(agent, method, body):
			sent.append(body["text"])
			return {"message_id": 1}, False

		with (
			patch.object(telegram_out, "_post", post),
			patch.object(
				telegram_out, "joined", lambda piece: (f"done via {TOOL_ID}", f"done via {TOOL_ID}")
			),
		):
			telegram_out._send_one("A", "1", [], None)
		self.assertEqual(len(sent), 1)
		self.assertNotIn(WORD, sent[0].lower())
