"""Save an agent as a site template from the builder chat (TPL-2 slice S2; design
plans/2026-12-07-templates-via-builder-design.md section 3b).

``propose_agent(agent, template={"save": true, ...})`` answers what would be stored, the values
the person chose and every problem; ``save_agent`` with the same template parks ONE card of kind
``template``; Confirm builds it again from the stored rows, refuses when it changed, and saves
through ``store.save``. Every refusal on this path names the next call.

Nothing is committed."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import cint

from jarvis.agents import builder, builder_templates, routine_store, telegram_cards
from jarvis.agents.site_templates import sharing, store
from jarvis.agents.site_templates.api import RESIDUAL
from jarvis.chat.actions_api import confirm_tool
from jarvis.exceptions import PermissionDeniedError
from jarvis.tests import test_agents_builder as base
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as

TEMPLATE = sharing.TEMPLATE
ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"
BRIEF = "List open notes. Warn me when more than 20 are open."
LIST_STEP = {
	"step_no": 1,
	"step": "erp.list",
	"out": "n",
	"params_json": json.dumps({"doctype": "Note", "fields": ["name"], "limit": 20}),
}
NOTIFY_STEP = {"step_no": 2, "step": "notify.owner", "params_json": '{"template": "Your notes are ready."}'}
QUESTION = {"key": "how_many", "text": "How many notes at most?", "value": 20}


class TemplateSaveCase(base.CardCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete(TEMPLATE)
		frappe.db.delete(sharing.ACCESS)
		frappe.db.delete(ROUTINE)
		# The portable check reads the site's real names; each test that checks names sets them.
		self.names = self._start(patch("jarvis.agents.stacks.env.site_names", return_value=[]))
		self.agent = self.make_agent(instructions=BRIEF)
		self.routine_name = self.routine(self.agent.name)

	# helpers

	def routine(self, agent: str, *, tried: bool = True, title: str = "Weekly notes") -> str:
		values = {"agent": agent, "title": title, "steps": [dict(LIST_STEP), dict(NOTIFY_STEP)]}
		name = routine_store.save_routine(values, owner=OWNER)
		if tried:
			self.finish_run(name)
		return name

	def finish_run(self, routine: str) -> None:
		doc = frappe.new_doc(RUN)
		doc.update(
			{
				"routine": routine,
				"routine_version": cint(frappe.db.get_value(ROUTINE, routine, "version")),
				"run_user": OWNER,
				"trigger": "dry_run",
				"status": "completed",
			}
		)
		doc.name = frappe.generate_hash(length=10)
		doc.db_insert()

	def template(self, **extra) -> dict:
		return {"save": True, "name": "Notes watch", "summary": "Warns about open notes.", **extra}

	def propose(self, user=OWNER, **template):
		return self.tool(
			"propose_agent", user=user, agent=self.agent.name, template=self.template(**template)
		)

	def confirm(self, token):
		with _as(OWNER):
			return confirm_tool(token)

	def rows(self):
		return frappe.get_all(TEMPLATE, fields=["*"])


class TestTheFlow(TemplateSaveCase):
	def test_propose_answers_candidates_stripped_and_the_next_call(self):
		out = self.propose()
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["agent"], self.agent.name)
		self.assertIn(
			{"value": 20, "where": "routines.r1.steps.1.limit"},
			[{"value": c["value"], "where": c["where"]} for c in out["candidates"]],
		)
		self.assertEqual(out["routines"][0]["routine"], self.routine_name)
		self.assertIn("template.questions", out["note"])
		self.assertIn("save_agent(", out["note"])
		self.assertEqual(out["residual"], RESIDUAL)
		self.assertEqual(self.rows(), [], "propose never writes")

	def test_a_question_is_put_where_its_value_stands(self):
		out = self.propose(questions=[QUESTION])
		self.assertTrue(out["valid"], out)
		q = out["questions"][0]
		self.assertEqual(q["used_in"], ["agent.instructions", "routines.r1.steps.1.params.limit"])
		self.assertEqual((q["type"], q["default"]), ("number", 20))
		self.assertEqual(out["candidates"], [], "a value that is a question is no candidate")

	def test_prepare_propose_card_confirm_and_the_row_equals_the_card(self):
		card, sealed, token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(questions=[QUESTION])}
		)
		self.assertEqual(card["kind"], "template")
		self.assertNotIn("draft", card, "a `draft` key turns it into a document draft card")
		self.assertEqual((card["action"], card["name"], card["version"]), ("create", "Notes watch", 1))
		self.assertEqual(card["agent_name"], self.agent.agent_name)
		self.assertEqual(card["questions"][0]["now"], "20")
		self.assertEqual(card["routines"][0]["title"], "Weekly notes")
		self.assertEqual(card["residual"], RESIDUAL)
		self.assertEqual(card["sharing"], builder_templates.SHARE_NOTE)
		self.assertEqual(self.rows(), [], "nothing is written before Confirm")
		# The sealed call is the full call and a fixed point while nothing changes.
		self.assertEqual(sealed["template"]["routines"], [self.routine_name])
		self.assertEqual(len(sealed["template"]["seal"]), 64)
		with _as(OWNER):
			self.assertEqual(builder.precheck("save_agent", sealed), sealed)
			line = builder.describe_save("save_agent", sealed)
		self.assertEqual(line, f"Save agent {self.agent.agent_name} as the template Notes watch, private")

		result = self.confirm(token)
		self.assertTrue(result["ok"], result)
		[row] = self.rows()
		self.assertEqual((row.owner, row.visibility, row.version), (OWNER, sharing.PRIVATE, 1))
		self.assertEqual((row.template_name, row.summary), (card["name"], card["summary"]))
		self.assertEqual(json.loads(row.stripped_json), card["stripped"])
		snapshot = json.loads(row.snapshot_json)
		self.assertEqual(row.checksum, store.checksum(snapshot))
		self.assertEqual(snapshot["agent"]["instructions"], BRIEF.replace("20", "{{ask.how_many}}"))
		self.assertEqual(snapshot["routines"][0]["steps"][0]["params"]["limit"], "{{ask.how_many}}")
		self.assertEqual([r["title"] for r in snapshot["routines"]], [r["title"] for r in card["routines"]])
		stored_q = snapshot["questions"][0]
		self.assertEqual(stored_q["text"], card["questions"][0]["text"])
		self.assertNotIn("value", stored_q, "the chosen value is never stored")
		self.assertEqual(stored_q["used_in"], ["agent.instructions", "routines.r1.steps.1.params.limit"])

	def test_the_model_cannot_forge_the_seal(self):
		_card, sealed, _token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(seal="forged")}
		)
		self.assertNotEqual(sealed["template"]["seal"], "forged")

	def test_save_again_is_a_new_version_of_the_same_template(self):
		_card, _sealed, token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template()}
		)
		self.assertTrue(self.confirm(token)["ok"])
		[first] = self.rows()
		out = self.propose()
		self.assertEqual(
			out["saved_before"],
			[{"template": first.template_id, "template_name": "Notes watch", "version": 1}],
		)
		card, sealed, token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(again=first.template_id)}
		)
		self.assertEqual(
			(card["action"], card["version"], card["current_name"]), ("update", 2, "Notes watch")
		)
		self.assertEqual(sealed["template"]["again"], first.name)
		with _as(OWNER):
			line = builder.describe_save("save_agent", sealed)
		self.assertIn("Save a new version of the template Notes watch (version 2)", line)
		self.assertTrue(self.confirm(token)["ok"])
		[again] = self.rows()
		self.assertEqual((again.name, again.version), (first.name, 2))


class TestRefusals(TemplateSaveCase):
	def test_someone_elses_agent_reads_as_a_missing_one(self):
		theirs = self.make_agent(OTHER)
		other = self.tool("propose_agent", agent=theirs.name, template={"save": True})
		missing = self.tool("propose_agent", agent="no-such-agent", template={"save": True})
		self.assertFalse(other["valid"])
		self.assertEqual(other["problems"], missing["problems"])
		self.assertIn(store.AGENT_NOT_FOUND, other["problems"][0])
		self.assertIn("propose_agent", other["problems"][0])
		message = self.refused("save_agent", {"agent": theirs.name, "template": {"save": True}})
		self.assertIn(store.AGENT_NOT_FOUND, message)
		self.assertEqual(self.rows(), [])

	def test_a_draft_agent_is_refused_with_the_go_live_call(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "is_draft", 1)
		frappe.clear_document_cache(DOCTYPE, self.agent.name)
		out = self.propose()
		self.assertIn(store.NOT_LIVE, out["problems"][0])
		self.assertIn(f"save_agent(agent={self.agent.name}, live=true)", out["problems"][0])

	def test_a_problem_blocks_with_its_sentence(self):
		problem = {
			"where": "routines.r1.steps.1.to",
			"message": "Step 1 sends to a fixed address. Make it a question, or send to the address from a record.",
		}
		with patch("jarvis.agents.site_templates.strip.problems_of", return_value=[problem]):
			out = self.propose()
			message = self.refused("save_agent", {"agent": self.agent.name, "template": self.template()})
		self.assertFalse(out["valid"])
		self.assertIn("The routine Weekly notes: Step 1 sends to a fixed address.", out["problems"][0])
		self.assertIn("The routine Weekly notes: Step 1 sends to a fixed address.", message)
		self.assertIn("propose_agent(", message)
		self.assertEqual(self.rows(), [])

	def test_a_portable_finding_names_kind_and_place_never_the_value(self):
		secret = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
		email = "ravi@example.com"
		frappe.db.set_value(
			DOCTYPE, self.agent.name, "instructions", f"Call Acme Traders. Mail {email}. Key {secret}."
		)
		frappe.clear_document_cache(DOCTYPE, self.agent.name)
		self.names.return_value = ["Acme Traders"]
		out = self.propose()
		self.assertFalse(out["valid"])
		shown = json.dumps(out)
		self.assertIn(
			"The instructions name Acme Traders, a real name on this site. Take the name out, or turn it "
			"into a question.",
			out["problems"],
		)
		self.assertIn(
			"The instructions hold an email address. Take it out: a template must work for anyone.",
			out["problems"],
		)
		self.assertIn(
			"The instructions hold what looks like a password, key or token. Take it out.", out["problems"]
		)
		self.assertNotIn(email, shown)
		self.assertNotIn(secret, shown)
		message = self.refused("save_agent", {"agent": self.agent.name, "template": self.template()})
		self.assertIn("Acme Traders", message)
		self.assertNotIn(email, message)
		self.assertNotIn(secret, message)
		self.assertEqual(self.rows(), [])

	def test_a_number_question_cannot_carry_a_phone_or_account_number(self):
		"""Security review: the portable check reads strings only, so a number question's default,
		min and max are checked as text. A hit names the kind and the question, never the value."""
		phone, account = 9876543210, 4111111111111111
		for value, kind in ((phone, "a phone number"), (account, "an account, card or chat number")):
			with self.subTest(kind=kind):
				frappe.db.set_value(DOCTYPE, self.agent.name, "instructions", f"Warn me above {value}.")
				frappe.clear_document_cache(DOCTYPE, self.agent.name)
				question = {"key": "limit_no", "text": "Above which number?", "value": value}
				out = self.propose(questions=[question])
				self.assertFalse(out["valid"], out)
				self.assertIn(
					f"The question limit_no holds {kind}. Take it out: a template must work for anyone.",
					out["problems"],
				)
				message = self.refused(
					"save_agent", {"agent": self.agent.name, "template": self.template(questions=[question])}
				)
				self.assertIn(kind, message)
				self.assertNotIn(str(value), message)
				for p in out["problems"]:
					self.assertNotIn(str(value), p)
		for field in ("min", "max"):
			with self.subTest(field=field):
				question = {**QUESTION, field: phone}
				out = self.propose(questions=[question])
				self.assertIn(
					"The question how_many holds a phone number. Take it out: a template must work for anyone.",
					out["problems"],
				)
		self.assertEqual(self.rows(), [])

	def test_an_ordinary_number_question_passes(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "instructions", BRIEF)
		frappe.clear_document_cache(DOCTYPE, self.agent.name)
		out = self.propose(questions=[{**QUESTION, "min": 1, "max": 500}])
		self.assertTrue(out["valid"], out)

	def test_a_number_in_a_stored_step_setting_is_checked_as_text(self):
		# The stored row: a real number in a filter of the routine's first step.
		params = {"doctype": "Note", "fields": ["name"], "limit": 20, "filters": {"idx": 9876543210}}
		frappe.db.set_value(
			"Jarvis Routine Step",
			{"parent": self.routine_name, "step_no": 1},
			"params_json",
			json.dumps(params),
		)
		out = self.propose()
		self.assertFalse(out["valid"], out)
		self.assertTrue(
			any(p.startswith("Step 1 of Weekly notes holds a phone number.") for p in out["problems"]),
			out["problems"],
		)
		self.assertNotIn("9876543210", json.dumps(out["problems"]))

	def test_a_name_made_a_question_keeps_no_default_and_ends_valid(self):
		"""The finding says "turn it into a question": that route must end valid, with the name
		nowhere in the stored template."""
		frappe.db.set_value(DOCTYPE, self.agent.name, "instructions", "Call Acme Traders first.")
		frappe.clear_document_cache(DOCTYPE, self.agent.name)
		self.names.return_value = ["Acme Traders"]
		self.assertFalse(self.propose()["valid"])
		question = {"key": "customer", "text": "Which customer first?", "value": "Acme Traders"}
		out = self.propose(questions=[question])
		self.assertTrue(out["valid"], out)
		self.assertNotIn("default", out["questions"][0])
		_card, _sealed, token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(questions=[question])}
		)
		self.assertTrue(self.confirm(token)["ok"])
		[row] = self.rows()
		self.assertNotIn("Acme Traders", row.snapshot_json)

	def test_a_name_says_what_record_it_is(self):
		finding = {
			"rule": "L6",
			"where": "agent.instructions",
			"message": "This names Acme Traders, a real name on this site. Remove it, or make it a question.",
		}
		with (
			patch.object(frappe.db, "table_exists", return_value=True),
			patch.object(frappe.db, "exists", side_effect=lambda doctype, *a, **k: doctype == "Customer"),
		):
			words = builder_templates._finding_words(finding, {})
		self.assertEqual(
			words,
			"The instructions name a customer: Acme Traders. Take the name out, or turn it into a question.",
		)

	def test_an_untried_routine_blocks_and_names_try_routine(self):
		fresh = self.routine(self.agent.name, tried=False, title="Daily notes")
		out = self.propose()
		self.assertFalse(out["valid"])
		self.assertIn(
			"Daily notes has not finished a run since its last change. Try it first. "
			f"Call try_routine(routine={fresh}), or leave it out of template.routines.",
			out["problems"],
		)
		message = self.refused("save_agent", {"agent": self.agent.name, "template": self.template()})
		self.assertIn(f"try_routine(routine={fresh})", message)
		# Leaving it out is the other way.
		self.assertTrue(self.propose(routines=[self.routine_name])["valid"])

	def test_the_agent_changed_after_the_card(self):
		_card, _sealed, token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(questions=[QUESTION])}
		)
		frappe.db.set_value(DOCTYPE, self.agent.name, "instructions", "List open notes. Warn me at 30.")
		frappe.clear_document_cache(DOCTYPE, self.agent.name)
		result = self.confirm(token)
		self.assertFalse(result.get("ok"), result)
		self.assertIn("changed after the card", json.dumps(result, default=str))
		self.assertIn("propose_agent(", json.dumps(result, default=str))
		self.assertEqual(self.rows(), [])

	def test_a_save_with_no_seal_is_no_confirmed_call(self):
		with self.assertRaises(PermissionDeniedError) as raised:
			self.tool("save_agent", agent=self.agent.name, template=self.template())
		self.assertIn("save_agent(", str(raised.exception))
		self.assertEqual(self.rows(), [])

	def test_question_used_in_is_the_servers_and_a_missing_value_blocks(self):
		given = {**QUESTION, "used_in": ["evil place!"], "default": 99, "secret": "zz"}
		out = self.propose(questions=[given])
		self.assertEqual(
			out["questions"][0]["used_in"], ["agent.instructions", "routines.r1.steps.1.params.limit"]
		)
		self.assertEqual(out["questions"][0]["default"], 20)
		self.assertNotIn("secret", out["questions"][0])
		lost = self.propose(questions=[{"key": "amount", "text": "Above which amount?", "value": 777}])
		self.assertFalse(lost["valid"])
		self.assertIn("The question amount: the value 777 is not in the agent.", lost["problems"][0])
		message = self.refused(
			"save_agent",
			{
				"agent": self.agent.name,
				"template": self.template(questions=[{"key": "amount", "text": "X?", "value": 777}]),
			},
		)
		self.assertIn("propose_agent(", message)

	def test_unknown_keys_are_dropped(self):
		template = self.template(
			visibility="Shared",
			owner=OTHER,
			snapshot={"agent": {"telegram_bot_token": "zz-token"}},
			questions=[{**QUESTION, "secret": "zz-secret"}],
		)
		_card, sealed, token = self.parked("save_agent", {"agent": self.agent.name, "template": template})
		self.assertLessEqual(set(sealed["template"]), set(builder_templates.SAVE_KEYS))
		self.assertNotIn("secret", sealed["template"]["questions"][0])
		self.assertTrue(self.confirm(token)["ok"])
		[row] = self.rows()
		self.assertEqual((row.owner, row.visibility), (OWNER, sharing.PRIVATE))
		self.assertNotIn("zz-token", row.snapshot_json)
		self.assertNotIn("zz-secret", row.snapshot_json)

	def test_every_refusal_on_this_path_names_the_next_call(self):
		cases = {
			"no agent": self.tool("propose_agent", template={"save": True})["problems"][0],
			"other keys": self.tool(
				"propose_agent", agent=self.agent.name, instructions="x", template={"save": True}
			)["problems"][0],
			"use mode": self.tool("propose_agent", agent=self.agent.name, template={"use": "x"})["problems"][
				0
			],
			"starter key": self.tool("propose_agent", agent=self.agent.name, template="daily_summary")[
				"problems"
			][0],
			"again missing": self.propose(again="site.nope-0000")["problems"][0],
			"routine missing": self.propose(routines=["nope"])["problems"][0],
		}
		calls = ("propose_agent", "save_agent", "propose_routine", "try_routine")
		for case, words in cases.items():
			with self.subTest(case=case):
				self.assertTrue(any(c in words for c in calls), words)


class TestTelegramText(unittest.TestCase):
	CARD = {
		"kind": "template",
		"action": "create",
		"agent_name": "Collections",
		"name": "Notes <watch>",
		"current_name": "",
		"summary": "Warns about open notes.",
		"version": 1,
		"brief": True,
		"skills": ["dunning-tone"],
		"routines": [{"title": "Weekly notes", "when": "Every Monday at 9:00 AM"}],
		"questions": [{"key": "how_many", "text": "How many notes at most?", "now": "20"}],
		"stripped": ["Company notes are left out."],
		"residual": RESIDUAL,
		"sharing": builder_templates.SHARE_NOTE,
	}

	def test_the_text_has_the_same_parts_as_the_web_card(self):
		text = telegram_cards.self_card_text(self.CARD)
		self.assertTrue(text.startswith("<b>Save as template Notes &lt;watch&gt;</b>"))
		for part in (
			"From agent: Collections",
			"Summary: Warns about open notes.",
			"Brief: kept",
			"Skills: dunning-tone",
			"Routine: Weekly notes (Every Monday at 9:00 AM)",
			"- How many notes at most? (now 20)",
			"Left out:",
			"- Company notes are left out.",
			RESIDUAL,
			builder_templates.SHARE_NOTE,
		):
			self.assertIn(part, text)
		self.assertNotIn("<watch>", text)

	def test_a_save_again_says_new_version(self):
		card = {**self.CARD, "action": "update", "current_name": "Notes watch", "version": 3}
		text = telegram_cards.self_card_text(card)
		self.assertTrue(text.startswith("<b>Save a new version of the template Notes watch</b>"))
		self.assertIn("Version: 3", text)
