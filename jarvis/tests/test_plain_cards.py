"""Plain confirm cards, plain level saves and plain refusals (Amendments 15 of
docs/agents-framework-contract.md).

A real-browser test found: the card of an everyday write showed the raw tool id and not
the text it would write; the create-agent card listed 38 tool names for a level; and
agents refused in tool language.
"""

from __future__ import annotations

import json
import re
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis import api
from jarvis.agents import builder, card
from jarvis.chat import agent_persona, user_agent_sync, user_agents
from jarvis.chat.confirm_card import build_card
from jarvis.chat.pending_actions import _seal
from jarvis.tests._pending_action_helpers import PendingActionTestMixin
from jarvis.tests._user_agent_helpers import DOCTYPE, OWNER, _as
from jarvis.tests.test_agents_abilities import AbilityCase
from jarvis.tests.test_agents_builder import CardCase
from jarvis.tests.test_agents_card import TELEGRAM_KEY, WEB_KEY
from jarvis.tests.test_confirm_gate import _spy_mint

READ = user_agents.LEVEL_READ
CHANGE = user_agents.LEVEL_CHANGE
CUSTOM = user_agents.LEVEL_CUSTOM
LONG = "Called the customer.\nThey will pay on Friday. " + "More detail. " * 120
TOOL_IDS = (
	"add_comment",
	"update_comment",
	"add_tag",
	"remove_tag",
	"assign_to",
	"unassign_from",
	"attach_to_doc",
	"submit_doc",
)
RAW_ID = re.compile(r"\b[a-z]+_[a-z_]+\b")


def _card(tool: str, args: dict, preview=None) -> dict:
	card_ = build_card(tool, args, preview if preview is not None else {"preview": False})
	assert isinstance(card_, dict), f"no card for {tool}"
	return card_


class TestPlainWriteCards(FrappeTestCase):
	def assert_plain(self, card_: dict):
		self.assertNotRegex(card_["headline"], RAW_ID, "the headline shows a tool id")

	def test_add_comment_says_what_it_does_and_shows_the_whole_text(self):
		c = _card("add_comment", {"doctype": "Sales Order", "name": "SAL-ORD-2026-00005", "content": LONG})
		self.assertEqual(c["kind"], "change")
		self.assertEqual(c["headline"], "Add a comment on Sales Order SAL-ORD-2026-00005")
		self.assertEqual(c["text"], {"label": "Comment", "body": LONG})
		self.assertEqual(c["targets"], ["SAL-ORD-2026-00005"])
		self.assert_plain(c)

	def test_add_comment_batch_lists_the_records(self):
		names = [f"SO-{i}" for i in range(30)]
		c = _card("add_comment", {"doctype": "Sales Order", "names": names, "content": "Shipped."})
		self.assertEqual(c["headline"], "Add a comment on 30 Sales Orders")
		self.assertEqual(c["targets"], names, "every record is listed")
		self.assertEqual((c["count"], c["extra"]), (30, 0))
		self.assertEqual(c["text"]["body"], "Shipped.")

	def test_update_comment_shows_old_and_new_text(self):
		with patch(
			"jarvis.chat.confirm_card._comment_before",
			return_value={"content": "Old note", "doctype": "ToDo", "name": "T-1"},
		):
			c = _card("update_comment", {"name": "abc123", "content": "New note"})
		self.assertEqual(c["headline"], "Change a comment on ToDo T-1")
		self.assertEqual(c["text"], {"label": "New text", "body": "New note"})
		self.assertEqual(c["old_text"], {"label": "Current text", "body": "Old note"})
		self.assert_plain(c)

	def test_update_comment_without_a_readable_old_text_still_shows_the_new_text(self):
		with patch("jarvis.chat.confirm_card._comment_before", return_value=None):
			c = _card("update_comment", {"name": "abc123", "content": "New note"})
		self.assertEqual(c["headline"], "Change a comment")
		self.assertEqual(c["text"]["body"], "New note")
		self.assertNotIn("old_text", c)

	def test_tags(self):
		c = _card("add_tag", {"doctype": "Customer", "name": "Acme", "tag": "vip"})
		self.assertEqual(c["headline"], "Add the tag vip to Customer Acme")
		self.assertEqual(c["rows"], [{"label": "Tag", "value": "vip"}])
		c = _card("remove_tag", {"doctype": "Customer", "names": ["A", "B"], "tag": "vip"})
		self.assertEqual(c["headline"], "Remove the tag vip from 2 Customers")
		self.assertEqual(c["targets"], ["A", "B"])
		for card_ in (c,):
			self.assert_plain(card_)

	def test_unassign_from(self):
		c = _card("unassign_from", {"doctype": "ToDo", "name": "T-1", "user": "a@example.com"})
		self.assertEqual(c["headline"], "Take a@example.com off ToDo T-1")
		self.assert_plain(c)

	def test_attach_to_doc_names_the_file_and_the_record(self):
		c = _card(
			"attach_to_doc",
			{
				"file_url": "/private/files/Invoice 7.pdf",
				"target_doctype": "Sales Invoice",
				"target_name": "SI-7",
			},
		)
		self.assertEqual(c["headline"], "Attach Invoice 7.pdf to Sales Invoice SI-7")
		self.assertEqual(c["targets"], ["SI-7"])
		self.assert_plain(c)

	def test_assign_and_submit_keep_their_cards_and_show_content(self):
		c = _card(
			"assign_to",
			{"doctype": "ToDo", "name": "T-1", "user": "a@example.com", "description": "Please call back"},
		)
		self.assertEqual(
			(c["kind"], c["assignee"], c["description"]), ("assign", "a@example.com", "Please call back")
		)
		c = _card("submit_doc", {"doctype": "Sales Order", "name": "SO-1"})
		self.assertEqual(c["kind"], "verb")
		self.assertIn("locks the document", c["consequence"])

	def test_send_email_create_and_update_cards_show_content(self):
		with patch("jarvis.chat.confirm_card._email_attachment_names", return_value=[]):
			c = _card("send_email", {"recipients": "a@example.com", "subject": "Hi", "content": "Body text"})
		self.assertEqual((c["kind"], c["body"]), ("email", "Body text"))
		c = _card(
			"create_doc",
			{"doctype": "ToDo", "values": {"description": "buy milk"}},
			{"would": {"name": "T-1", "description": "buy milk"}},
		)
		self.assertEqual(c["kind"], "create")
		self.assertIn("buy milk", [r["value"] for r in c["rows"]])

	def test_labels_lose_control_characters_and_the_text_shows_hidden_ones(self):
		c = _card("add_tag", {"doctype": "Customer", "name": "Ac‮me\x00", "tag": "v\nip​"})
		self.assertNotRegex(c["headline"], "[‮\x00​\n]")
		c = _card("add_comment", {"doctype": "ToDo", "name": "T-1", "content": "a‮b"})
		self.assertNotIn("‮", c["text"]["body"], "a hidden character is shown as a marker")

	def test_a_call_the_tool_would_refuse_has_no_change_card(self):
		self.assertIsNone(build_card("add_comment", {"doctype": "ToDo", "names": [], "content": "x"}, {}))

	def test_the_fallback_headline_reads_a_plain_label(self):
		# The one-line summary the gate stores for a tool with no card keeps the key
		# fields; the SPA turns the tool id into its label (actionSummary.plainSummary).
		self.assertTrue(
			api._describe_call("add_comment", {"doctype": "ToDo", "name": "T-1"}).startswith("add_comment")
		)


class TestParkedWriteCards(FrappeTestCase):
	def test_each_curated_write_parks_a_plain_card_equal_to_what_runs(self):
		calls = (
			("add_comment", {"doctype": "ToDo", "name": "x", "content": LONG}, "Add a comment on ToDo x"),
			("update_comment", {"name": "x", "content": "c"}, None),
			("add_tag", {"doctype": "ToDo", "name": "x", "tag": "t"}, "Add the tag t to ToDo x"),
			("remove_tag", {"doctype": "ToDo", "name": "x", "tag": "t"}, "Remove the tag t from ToDo x"),
			(
				"attach_to_doc",
				{"file_url": "/f.pdf", "target_doctype": "ToDo", "target_name": "x"},
				"Attach f.pdf to ToDo x",
			),
			("unassign_from", {"doctype": "ToDo", "name": "x", "user": "u@example.com"}, None),
		)
		for tool, args, headline in calls:
			with self.subTest(tool=tool):
				patcher, captured = _spy_mint()
				with patch("jarvis.api.dispatch") as disp, patcher:
					r = api._run_tool(tool, dict(args))
				self.assertFalse(disp.called)
				self.assertEqual(r["data"]["status"], "pending_confirmation", r)
				kwargs = captured["kwargs"]
				parked = kwargs["preview"]["card"]
				self.assertEqual(parked["kind"], "change")
				if headline:
					self.assertEqual(parked["headline"], headline)
				self.assertNotRegex(parked["headline"], RAW_ID)
				# The card is built from the very call that is sealed and run.
				self.assertEqual(kwargs["args"], args)
				rebuilt = build_card(tool, kwargs["args"], {"preview": False})
				for key in ("headline", "text", "targets"):
					self.assertEqual(parked.get(key), rebuilt.get(key), key)
				if "content" in args:
					self.assertEqual(parked["text"]["body"], args["content"])


class TestChangeCardSeal(PendingActionTestMixin, FrappeTestCase):
	def test_an_edited_change_card_is_tampered(self):
		args = {"doctype": "ToDo", "name": "pa-probe", "content": "Pay on Friday."}
		card_ = _card("add_comment", args)
		conv = self.make_conv()
		name = self.park(conv, tool="add_comment", args=args, card=card_, preview={"card": card_})
		call = _seal.unseal_call(self.row(name))
		self.assertEqual(call["args"], args)
		edited = {**card_, "text": {**card_["text"], "body": "Pay on Monday."}}
		self.set_col(name, card=json.dumps(edited))
		with self.assertRaises(_seal.SealError) as ctx:
			_seal.unseal_call(self.row(name))
		self.assertEqual(ctx.exception.reason_code, "tampered")


class TestLevelSaveCard(CardCase):
	def assert_no_tool_names(self, card_: dict):
		text = json.dumps(card_)
		for tool in (
			"add_comment",
			"call_connector",
			"save_routine",
			"propose_routine",
			"download_pdf",
			"get_list",
		):
			self.assertNotIn(tool, text)

	def test_a_save_shows_the_same_plain_lines_as_the_agent_card_and_no_level_word(self):
		# One level since Amendments 21: ``ability`` is accepted and ignored, so every call gives one card.
		for spec in ({}, {"ability": "read"}, {"ability": "change"}):
			with self.subTest(spec=spec):
				c, sealed, _t = self.parked("save_agent", {"agent_name": "Same", **spec})
				tools = user_agents.ability_tools({"ability_level": CHANGE})
				lines = card.level_lines(CHANGE, tools)
				self.assertEqual(c["ability_label"], "Standard")
				self.assertEqual(c["ability_lines"], lines)
				self.assertEqual(lines, card.ability_view({"ability_level": CHANGE}, tools)["abilities"])
				self.assertEqual((c["tools"]["read"], c["tools"]["write"]), ([], []))
				self.assertEqual(c["tools"]["count"], len(tools))
				self.assert_no_tool_names(c)
				for word in ("Read only", "Can make changes"):
					self.assertNotIn(word, json.dumps(c))
				# The sealed call carries neither a level nor a tool list.
				self.assertNotIn("ability", sealed)
				self.assertNotIn("tools", sealed)

	def test_a_custom_save_lists_names_in_true_groups(self):
		tools = ["get_list", "send_email", "download_pdf", "export_excel", "propose_routine", "save_routine"]
		c, sealed, _t = self.parked("save_agent", {"agent_name": "Custom", "tools": tools})
		self.assertEqual(c["ability_label"], CUSTOM)
		self.assertEqual(c["ability_lines"], [])
		self.assertEqual(c["tools"]["read"], ["get_list"])
		self.assertEqual(c["tools"]["write"], ["send_email"])
		self.assertEqual(c["tools"]["files"], ["download_pdf", "export_excel"])
		self.assertEqual(c["tools"]["routines"], ["propose_routine", "save_routine"])
		self.assertEqual(sorted(sealed["tools"]), sorted(tools))

	def test_an_update_that_keeps_the_level_is_unchanged(self):
		agent = self.make_agent(tools_json="[]", ability_level=READ, enabled=1, agent_name="Keeps")
		c, _s, _t = self.parked("save_agent", {"agent": agent.name, "agent_name": "Renamed"})
		self.assertFalse(c["tools"]["changed"])
		self.assertFalse(c["ability_changed"])


class TestAboutYouBlock(AbilityCase):
	"""One persona for every agent (Amendments 21): the old per-level ``ABOUT_YOU`` texts are gone,
	the self-knowledge section is built from the agent's real tools (``agent_persona``)."""

	def body(self, **values):
		agent = self.make_agent(**values)
		with patch.object(user_agent_sync.card, "models_offered", return_value=[]):
			entry = next(e for e in user_agent_sync.build_payload() if e["id"] == agent.agent_id)
		return entry["body"]

	def test_a_new_agent_hears_what_it_can_and_cannot_do(self):
		body = self.body(tools_json="[]", ability_level=CHANGE, enabled=1)
		self.assertIn(
			"You can: read records and run reports; create, update, delete, submit and cancel", body
		)
		self.assertIn("You cannot send email", body)
		self.assertIn(agent_persona.NO_AGENTS, body)
		self.assertIn(agent_persona.HOW_TO, body)

	def test_an_agent_acts_without_a_prose_confirm(self):
		# HR-4 (owner 2026-12-04): the card comes first; the person may approve it in words.
		text = agent_persona.CARD_RULE
		self.assertIn("do it right away", text)
		self.assertIn('Never ask "shall I?" in place of a card.', text)
		self.assertIn("button or in words", text)
		self.assertIn("card", text)
		self.assertNotIn("always ask", text)

	def test_no_agent_is_told_to_ask_first(self):
		body = self.body(tools_json="[]", ability_level=CHANGE, enabled=1)
		self.assertNotIn("Ask before", body)

	def test_every_agent_hears_the_card_rule_once(self):
		# BASE-1: the card rule is house rule HR-4, the same for every agent.
		body = self.body(tools_json='["get_list"]', ability_level=CUSTOM, enabled=1)
		self.assertEqual(body.count(agent_persona.CARD_RULE), 1)
		body = self.body(tools_json='["create_doc"]', ability_level=CUSTOM, enabled=1, agent_name="Writer")
		self.assertEqual(body.count(agent_persona.CARD_RULE), 1)

	def test_the_framework_is_short_plain_and_free_of_dashes(self):
		body = self.body(tools_json="[]", ability_level=CHANGE, enabled=1)
		framework = body.split(agent_persona.OWNER_HEAD)[0]
		self.assertLessEqual(len(framework), agent_persona.FRAMEWORK_BUDGET)
		self.assertNotRegex(framework, "[\u2013\u2014]")

	def test_the_block_sits_before_the_owners_instructions(self):
		body = self.body(tools_json="[]", ability_level=READ, enabled=1, instructions="OWNER TEXT")
		self.assertLess(body.index("You can: "), body.index("OWNER TEXT"))


class TestPlainRefusals(AbilityCase):
	def test_a_tool_the_agent_does_not_have_is_not_set_up_with_no_tool_name(self):
		agent = self.level_agent(CHANGE)
		key = WEB_KEY.format(agent.agent_id)
		self.assertEqual(user_agents.tool_refusal(key, OWNER, "add_comment"), user_agents.NOT_SET_UP)
		# Email has its own add-on, so with it off the sentence says email (still no tool name).
		self.assertEqual(user_agents.tool_refusal(key, OWNER, "send_email"), user_agents.EMAIL_OFF)
		self.assertIsNone(user_agents.tool_refusal(key, OWNER, "create_doc"))

	def test_a_stored_read_only_agent_is_the_one_level_and_may_change_records(self):
		agent = self.level_agent(READ)
		key = WEB_KEY.format(agent.agent_id)
		for tool in ("create_doc", "delete_doc", "run_method", "get_list"):
			self.assertIsNone(user_agents.tool_refusal(key, OWNER, tool), tool)

	def test_a_can_make_changes_agent_refuses_without_a_tool_name(self):
		agent = self.level_agent(CHANGE)
		out = user_agents.tool_refusal(WEB_KEY.format(agent.agent_id), OWNER, "send_email")
		self.assertNotIn("send_email", out)
		self.assertNotIn("tool", out)

	def test_a_custom_agent_hears_no_tool_name_either(self):
		agent = self.make_agent(tools_json='["get_list"]', enabled=1)
		self.assertEqual(
			user_agents.tool_refusal(WEB_KEY.format(agent.agent_id), OWNER, "add_comment"),
			user_agents.CUSTOM_NOT_SET_UP,
		)


class TestTelegramWinsOverTheToolSentence(AbilityCase):
	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.agents.channels.link_refusal", return_value=None))

	def test_a_custom_agents_telegram_key_gets_the_telegram_sentence(self):
		agent = self.make_agent(tools_json='["get_list"]', enabled=1)
		key = TELEGRAM_KEY.format(agent.agent_id)
		for tool in ("add_comment", "send_email", "download_pdf"):
			with self.subTest(tool=tool):
				self.assertEqual(user_agents.tool_refusal(key, OWNER, tool), user_agents.TELEGRAM_READ_ONLY)

	def test_a_read_only_agents_telegram_key_too(self):
		agent = self.level_agent(READ)
		self.assertEqual(
			user_agents.tool_refusal(TELEGRAM_KEY.format(agent.agent_id), OWNER, "add_comment"),
			user_agents.TELEGRAM_READ_ONLY,
		)

	def test_a_read_outside_the_picks_keeps_the_pick_sentence(self):
		agent = self.make_agent(tools_json='["get_list"]', enabled=1)
		out = user_agents.tool_refusal(TELEGRAM_KEY.format(agent.agent_id), OWNER, "get_doc")
		self.assertEqual(out, user_agents.CUSTOM_NOT_SET_UP)


__all__ = ["DOCTYPE", "TOOL_IDS", "_as", "builder"]
