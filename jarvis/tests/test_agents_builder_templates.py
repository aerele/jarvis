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
		# The check rate limit counts per person per minute in the cache: a minute of its own per
		# test, so tests never share a count.
		self._start(
			patch.object(builder_templates, "_minute", return_value=int(frappe.generate_hash(length=8), 16))
		)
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
		# "questions": [] is the person's answer "ask nothing": without the key a first save_agent
		# is refused with the values that could be questions (wave 31, ``QUESTIONS_FIRST``).
		return {
			"save": True,
			"name": "Notes watch",
			"summary": "Warns about open notes.",
			"questions": [],
			**extra,
		}

	def propose(self, user=OWNER, **template):
		return self.tool(
			"propose_agent", user=user, agent=self.agent.name, template=self.template(**template)
		)

	def confirm(self, token):
		with _as(OWNER):
			return confirm_tool(token)

	def rows(self):
		return frappe.get_all(TEMPLATE, fields=["*"])

	def set_brief(self, text: str, agent=None) -> None:
		name = agent or self.agent.name
		frappe.db.set_value(DOCTYPE, name, "instructions", text)
		frappe.clear_document_cache(DOCTYPE, name)

	def set_step(self, params: dict, routine=None, step_no: int = 1) -> None:
		frappe.db.set_value(
			"Jarvis Routine Step",
			{"parent": routine or self.routine_name, "step_no": step_no},
			"params_json",
			json.dumps(params),
		)

	def plan(self, **template):
		with _as(OWNER):
			return builder_templates.Plan.build(
				OWNER, {"agent": self.agent.name, "template": self.template(**template)}
			)

	def save_now(self, **template):
		"""Park the card and confirm it; the saved row."""
		_card, _sealed, token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(**template)}
		)
		self.assertTrue(self.confirm(token)["ok"])
		return frappe.get_all(TEMPLATE, fields=["*"], order_by="modified desc")[0]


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
		self.assertEqual(sealed["template"]["version"], 1)

		result = self.confirm(token)
		self.assertTrue(result["ok"], result)
		with _as(OWNER):
			self.assertEqual(
				builder.describe_save("save_agent", sealed), line, "the same line after the save"
			)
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
		self.assertEqual(sealed["template"]["version"], 2)
		self.assertTrue(self.confirm(token)["ok"])
		[again] = self.rows()
		self.assertEqual((again.name, again.version), (first.name, 2))
		# Live wave 31 fault: the line drawn again after Confirm said "version 3". It describes
		# the sealed call, so before and after the save it is the same line.
		with _as(OWNER):
			self.assertEqual(builder.describe_save("save_agent", sealed), line)


class TestWave31(TemplateSaveCase):
	"""Faults the live checks of 2026-12-07 found on the save-as-template path."""

	def test_a_first_save_with_no_name_parks_nothing_and_asks_for_the_name(self):
		message = self.refused(
			"save_agent",
			{"agent": self.agent.name, "template": {"save": True, "summary": "S", "questions": []}},
		)
		self.assertIn("Give template.name: the name the person asked for, or ask them.", message)
		self.assertIn(f"save_agent(agent={self.agent.name}", message)
		self.assertEqual(self.rows(), [])
		out = self.tool("propose_agent", agent=self.agent.name, template={"save": True, "summary": "S"})
		self.assertFalse(out["valid"])
		self.assertTrue(any("Give template.name" in p for p in out["problems"]), out["problems"])

	def test_a_save_again_keeps_the_stored_name(self):
		first = self.save_now()
		_card, sealed, _token = self.parked(
			"save_agent",
			{
				"agent": self.agent.name,
				"template": {"save": True, "again": first.template_id, "questions": []},
			},
		)
		self.assertEqual(sealed["template"]["name"], "Notes watch")

	def test_an_empty_summary_with_no_description_asks_for_one_line(self):
		self.assertTrue(builder_templates.REQUIRE_SUMMARY)
		frappe.db.set_value(DOCTYPE, self.agent.name, "description", "")
		frappe.clear_document_cache(DOCTYPE, self.agent.name)
		message = self.refused(
			"save_agent", {"agent": self.agent.name, "template": self.template(summary="")}
		)
		self.assertIn("Give template.summary: one short line on what the agent does", message)
		self.assertEqual(self.rows(), [])
		# The agent's description stands in for it.
		frappe.db.set_value(DOCTYPE, self.agent.name, "description", "Watches notes.")
		frappe.clear_document_cache(DOCTYPE, self.agent.name)
		_card, sealed, _token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(summary="")}
		)
		self.assertEqual(sealed["template"]["summary"], "Watches notes.")

	def test_save_agent_without_propose_still_offers_the_questions(self):
		bare = {k: v for k, v in self.template().items() if k != "questions"}
		message = self.refused("save_agent", {"agent": self.agent.name, "template": bare})
		self.assertIn("Nothing is saved. Ask the person which of these values", message)
		self.assertIn("Values the person chose that can become questions", message)
		self.assertIn("20", message)
		self.assertIn('To ask nothing, give "questions": [].', message)
		self.assertEqual(self.rows(), [])
		# Their answer either way parks the card.
		self.parked("save_agent", {"agent": self.agent.name, "template": {**bare, "questions": []}})

	def test_a_refusal_with_problems_carries_the_candidates(self):
		bare = {k: v for k, v in self.template().items() if k != "questions"}
		message = self.refused("save_agent", {"agent": self.agent.name, "template": {**bare, "name": ""}})
		self.assertIn("Give template.name", message)
		self.assertIn("Values the person chose that can become questions", message)

	def test_ids_come_with_their_titles_and_the_ids_note(self):
		out = self.propose()
		self.assertEqual((out["agent"], out["agent_name"]), (self.agent.name, self.agent.agent_name))
		self.assertEqual(out["ids_note"], builder.IDS_NOTE)
		_card, sealed, _token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template()}
		)
		with _as(OWNER):
			receipt = builder_templates.save(OWNER, sealed)  # the call Confirm runs
		self.assertEqual(receipt["ids_note"], builder.IDS_NOTE)
		self.assertEqual(
			(receipt["template_name"], receipt["agent_name"]), ("Notes watch", self.agent.agent_name)
		)
		routine = self.tool("propose_routine", agent=self.agent.name, routine="Weekly notes")
		self.assertEqual(routine["routine"], self.routine_name)
		self.assertEqual(routine["current_title"], "Weekly notes")
		self.assertEqual(routine["agent_name"], self.agent.agent_name)
		self.assertEqual(routine["ids_note"], builder.IDS_NOTE)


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
		# M1: "Acme Traders" is no record the owner can read here, so no name and no kind.
		self.assertIn(
			"The instructions name a real person or company of this site. Take the name out, or turn it "
			"into a question.",
			out["problems"],
		)
		self.assertNotIn("Acme Traders", shown)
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
		self.assertIn("a real person or company of this site", message)
		self.assertNotIn("Acme Traders", message)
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

	def test_a_name_says_what_record_it_is_only_when_the_owner_reads_it(self):
		"""M1: the name and its kind only for the owner's own stored text and a record they can
		read (``frappe.get_list`` applies their permissions); else no name and no kind."""
		finding = {
			"rule": "L6",
			"where": "agent.instructions",
			"message": "This names Acme Traders, a real name on this site. Remove it, or make it a question.",
		}
		readable = patch.object(
			frappe, "get_list", side_effect=lambda doctype, **k: ["CUST-1"] if doctype == "Customer" else []
		)
		with readable, patch.object(frappe.db, "exists", return_value=True):
			words = builder_templates._finding_words(finding, {}, {})
		self.assertEqual(
			words,
			"The instructions name a customer: Acme Traders. Take the name out, or turn it into a question.",
		)
		with (
			patch.object(frappe, "get_list", return_value=[]),
			patch.object(frappe.db, "exists", return_value=True),
		):
			words = builder_templates._finding_words(finding, {}, {})
		self.assertEqual(
			words,
			"The instructions name a real person or company of this site. Take the name out, or turn it "
			"into a question.",
		)
		with (
			patch.object(frappe, "get_list", side_effect=frappe.PermissionError),
			patch.object(frappe.db, "exists", return_value=True),
		):
			words = builder_templates._finding_words(finding, {}, {})
		self.assertNotIn("Acme", words)

	def test_a_name_in_text_the_model_wrote_is_never_echoed_nor_looked_up(self):
		"""M1: the template name, the summary and a question are the model's text: no name, no
		kind, and no record lookup (no oracle)."""
		for where, place in (
			("questions.who.text", "The question who names"),
			("summary", "The summary names"),
			("template_name", "The template name names"),
		):
			finding = {
				"rule": "L6",
				"where": where,
				"message": "This names Acme Traders, a real name on this site. Remove it, or make it a question.",
			}
			with self.subTest(where=where), patch.object(frappe, "get_list") as get_list:
				words = builder_templates._finding_words(finding, {}, {})
				get_list.assert_not_called()
			self.assertEqual(words, f"{place} a real person or company of this site. Use other words.")

	def test_template_checks_are_rate_limited_per_person(self):
		"""M1: at most ``CHECKS_PER_MINUTE`` checks a minute; the refusal names the next call."""
		with patch.object(builder_templates, "CHECKS_PER_MINUTE", 2):
			self.assertTrue(self.propose()["valid"])
			self.assertTrue(self.propose()["valid"])
			out = self.propose()
			message = self.refused("save_agent", {"agent": self.agent.name, "template": self.template()})
		self.assertFalse(out["valid"])
		self.assertIn("Too many template checks. Wait a minute", out["problems"][0])
		self.assertIn(f"propose_agent(agent={self.agent.name}", out["problems"][0])
		self.assertIn("Too many template checks", message)

	def test_findings_past_the_cap_are_counted_not_looked_up(self):
		"""L6: at most ``MAX_PROBLEMS`` findings are worded (and looked up); the rest are a count."""
		many = [
			{
				"rule": "L6",
				"where": "agent.instructions",
				"message": f"This names Name{n}, a real name on this site. Remove it, or make it a question.",
			}
			for n in range(30)
		]
		with (
			patch("jarvis.agents.site_templates.store.findings", return_value=many),
			patch.object(builder_templates, "_readable_kind", return_value="") as lookup,
		):
			out = self.propose()
		self.assertLessEqual(lookup.call_count, builder_templates.MAX_PROBLEMS)
		self.assertEqual(len(out["problems"]), builder_templates.MAX_PROBLEMS + 1)
		self.assertEqual(out["problems"][-1], "And 10 more like these.")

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
		"""Each refusal on its own: the propose answer, the save_agent refusal (precheck) and the
		message the model reads. A refusal that names no call is a dead end for a model that
		never loaded the builder guide."""
		calls = ("propose_agent", "save_agent", "try_routine")
		agent = self.agent.name
		# Many checks in one test: no rate limit here (it has its own case below), or a refusal
		# would pass for the wrong reason.
		self._start(patch.object(builder_templates, "CHECKS_PER_MINUTE", 10_000))

		def both(template, **extra):
			out = self.tool("propose_agent", agent=agent, template=template, **extra)
			refused = self.refused("save_agent", {"agent": agent, "template": template, **extra})
			return [out["problems"][0], refused]

		cases = {
			"no agent": [
				self.tool("propose_agent", template={"save": True})["problems"][0],
				self.refused("save_agent", {"template": {"save": True}}),
			],
			"other keys": both({"save": True}, instructions="x"),
			"use mode": both({"use": "x"}),
			"starter key": both("daily_summary"),
			"not an object": both(["save"]),
			"again missing": both(self.template(again="site.nope-0000")),
			"routine missing": both(self.template(routines=["nope"])),
			"routines not a list": both(self.template(routines={"a": 1})),
			"summary with < >": both(self.template(summary="<b>Hi</b>")),
			"summary not text": both(self.template(summary=5)),
			"name with < >": both(self.template(name="<i>N</i>")),
		}
		# A problem list item says what to fix; the answer's note and the save_agent refusal name
		# the call.
		short = self.template(questions=[{"key": "x", "text": "X?", "value": "a"}])
		cases["a question problem"] = [
			self.tool("propose_agent", agent=agent, template=short)["note"],
			self.refused("save_agent", {"agent": agent, "template": short}),
		]
		frappe.db.set_value(DOCTYPE, agent, "is_draft", 1)
		frappe.clear_document_cache(DOCTYPE, agent)
		cases["draft agent"] = both(self.template())
		frappe.db.set_value(DOCTYPE, agent, "is_draft", 0)
		frappe.clear_document_cache(DOCTYPE, agent)
		with patch.object(builder_templates, "CHECKS_PER_MINUTE", 0):
			cases["rate limit"] = both(self.template())
		for case, messages in cases.items():
			for n, words in enumerate(messages):
				with self.subTest(case=case, where=("propose", "save_agent")[n]):
					self.assertTrue(any(c in words for c in calls), words)
		# The fixed sentences each name their call on their own.
		for constant in (
			builder_templates.NEEDS_AGENT,
			builder_templates.NOT_AN_OBJECT,
			builder_templates.BOTH_MODES,
			builder_templates.NOT_SAVE,
			builder_templates.ONLY_TEMPLATE,
			builder_templates.NOT_LIVE,
			builder_templates.NOT_TRIED,
			builder_templates.ROUTINE_MISSING,
			builder_templates.NOT_A_LIST,
			builder_templates.TOO_MANY_ROUTINES,
			builder_templates.AGAIN_MISSING,
			builder_templates.OTHER_SOURCE,
			builder_templates.TOO_MANY_CHECKS,
			builder_templates.FIX_THEN,
			builder_templates.CHANGED_SINCE_CARD,
			builder_templates.NOT_CARDED,
			builder_templates.STORE_REFUSED,
			builder_templates.THEN_AGAIN,
		):
			with self.subTest(constant=constant[:40]):
				self.assertTrue(any(c in constant for c in calls), constant)


class TestReviewFixes(TemplateSaveCase):
	"""The review of TPL-2 S2 (plans/2026-12-06-build-waves/S2-save-as-template-review.md)."""

	# H1
	def test_choices_only_on_a_choice_question_and_the_card_shows_them(self):
		self.set_brief("Use a firm tone. Warn me when more than 20 are open.")
		text_q = {"key": "tone", "text": "Which tone?", "value": "firm", "choices": ["secret data"]}
		out = self.propose(questions=[text_q])
		self.assertFalse(out["valid"])
		self.assertIn(
			"The question tone: only a choice question has choices. Leave choices out.", out["problems"]
		)
		lost = self.propose(questions=[{**text_q, "type": "choice", "choices": ["soft", "kind"]}])
		self.assertIn("The question tone: its value must be one of its choices.", lost["problems"])
		limits = {"key": "tone", "text": "Which tone?", "value": "firm", "min": 1}
		self.assertIn(
			"The question tone: only a number question has min and max. Leave them out.",
			self.propose(questions=[limits])["problems"],
		)
		choice = {**text_q, "type": "choice", "choices": ["firm", "soft"]}
		number = {**QUESTION, "min": 1, "max": 500}
		card, _sealed, _token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(questions=[choice, number])}
		)
		by_key = {q["key"]: q for q in card["questions"]}
		self.assertEqual(by_key["tone"]["choices"], ["firm", "soft"])
		self.assertEqual(by_key["how_many"]["range"], "Between 1 and 500")
		text = telegram_cards.self_card_text(card)
		self.assertIn("Choices: firm, soft", text)
		self.assertIn("Between 1 and 500", text)

	# H2
	def test_a_value_that_is_only_part_of_a_name_is_refused(self):
		self.set_brief("Ask Jane Doe to approve. Warn me when more than 20 are open.")
		self.names.return_value = ["Jane Doe"]
		part = {"key": "who", "text": "Who approves?", "value": "Jane"}
		out = self.propose(questions=[part])
		self.assertFalse(out["valid"], out)
		self.assertIn(
			"The question who covers only part of a name in the instructions. Use the whole name.",
			out["problems"],
		)
		self.assertNotIn("Doe", json.dumps(out["problems"]))
		whole = self.propose(questions=[{**part, "value": "Jane Doe"}])
		self.assertTrue(whole["valid"], whole)

	# H3
	def test_a_record_name_as_a_text_question_keeps_no_default(self):
		# A literal record type in a filter on a Link field: a PROBLEM place (3c).
		self.set_step(
			{"doctype": "ToDo", "fields": ["name"], "limit": 20, "filters": {"reference_type": "Customer"}}
		)
		self.assertFalse(self.propose()["valid"])
		question = {"key": "kind", "text": "Which record type?", "value": "Customer", "type": "text"}
		out = self.propose(questions=[question])
		self.assertTrue(out["valid"], out)
		self.assertNotIn("default", out["questions"][0])
		row = self.save_now(questions=[question])
		stored = json.loads(row.snapshot_json)["questions"][0]
		self.assertNotIn("default", stored)
		self.assertNotIn("Customer", row.snapshot_json)

	# M2
	def test_a_value_left_in_a_place_the_fill_skips_is_refused(self):
		routine = self.routine(self.agent.name, title="Notes over 20")
		out = self.propose(routines=[routine], questions=[QUESTION])
		self.assertFalse(out["valid"])
		self.assertIn(
			"The question how_many still stands in the title of routine 1: change it first.",
			out["problems"],
		)
		# "5,000" in the brief is the value 5000 of the step limit.
		self.set_brief("List open notes. Warn me above 5,000 of them.")
		self.set_step({"doctype": "Note", "fields": ["name"], "limit": 5000})
		big = {"key": "most", "text": "How many at most?", "value": 5000}
		out = self.propose(routines=[self.routine_name], questions=[big])
		self.assertIn("The question most still stands in the instructions: change it first.", out["problems"])
		for p in out["problems"]:
			self.assertNotIn("5,000", p)

	# M3
	def test_again_only_for_this_agents_own_template(self):
		first = self.save_now()
		other_agent = self.make_agent(agent_name="Other notes", instructions=BRIEF)
		self.routine(other_agent.name)
		out = self.tool(
			"propose_agent", agent=other_agent.name, template=self.template(again=first.template_id)
		)
		self.assertFalse(out["valid"])
		self.assertIn(store.OTHER_SOURCE, out["problems"][0])
		self.assertIn(f"propose_agent(agent={other_agent.name}", out["problems"][0])
		self.assertIn("without again", out["problems"][0])
		# The store refuses it too, whoever calls it.
		with _as(OWNER), self.assertRaises(frappe.ValidationError) as raised:
			store.save(OWNER, other_agent.name, template_name="X", name=first.name)
		self.assertIn(store.OTHER_SOURCE, str(raised.exception))

	def test_again_on_someone_elses_template_reads_as_missing(self):
		mine = self.save_now()
		theirs = self.make_agent(OTHER, instructions=BRIEF)
		out = self.tool(
			"propose_agent", user=OTHER, agent=theirs.name, template=self.template(again=mine.template_id)
		)
		self.assertFalse(out["valid"])
		self.assertIn(sharing.NOT_FOUND, out["problems"][0])
		self.assertIn("propose_agent(", out["problems"][0])

	def test_again_on_a_shared_template_says_who_sees_it_on_the_card_and_the_line(self):
		first = self.save_now()
		with _as(OWNER):
			store.set_access(
				OWNER, first.name, sharing.SHARED, [{"principal_type": "User", "principal": OTHER}]
			)
		card, sealed, token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(again=first.template_id)}
		)
		self.assertEqual(card["shared_with"], 1)
		self.assertEqual(card["sharing"], builder_templates.SHARED_NOTE.format(count=1))
		with _as(OWNER):
			line = builder.describe_save("save_agent", sealed)
		self.assertIn("shared with 1 people or roles: they see this version", line)
		# L4: a share changed after the card changes the seal: Confirm refuses.
		with _as(OWNER):
			store.set_access(OWNER, first.name, sharing.PRIVATE, [])
		result = self.confirm(token)
		self.assertFalse(result.get("ok"), result)
		self.assertIn("changed after the card", json.dumps(result, default=str))

	# M4
	def test_hidden_and_format_characters_are_cleaned_and_angles_refused(self):
		hidden = "Warns\u202e about\u200b open\U000e0041 notes."
		question = {**QUESTION, "text": "How\u200b many\u2066 notes?", "type": "number"}
		plan = self.plan(summary=hidden, questions=[question])
		self.assertEqual(plan.summary, "Warns about open notes.")
		self.assertEqual(plan.questions[0]["text"], "How many notes?")
		out = self.propose(questions=[{**QUESTION, "text": "How many <b>notes</b>?"}])
		self.assertFalse(out["valid"])
		self.assertTrue(any("cannot contain angle brackets" in p for p in out["problems"]), out["problems"])

	# M5 and the phone versus amount rule
	def test_a_minus_sign_or_a_fraction_does_not_hide_a_phone_in_min_or_max(self):
		for field, value in (("min", -9876543210), ("max", 123456789012.5)):
			with self.subTest(field=field):
				out = self.propose(questions=[{**QUESTION, field: value}])
				self.assertIn(
					"The question how_many holds a phone number. Take it out: a template must work for anyone.",
					out["problems"],
				)

	def test_an_amount_in_a_number_place_is_no_phone(self):
		# A limit and a money cap are counts and amounts: 10 digits there is no phone.
		self.set_step({"doctype": "Note", "fields": ["name"], "limit": 9876543210})
		frappe.db.set_value(DOCTYPE, self.agent.name, "money_cap", 1500000000)
		frappe.clear_document_cache(DOCTYPE, self.agent.name)
		out = self.propose()
		self.assertTrue(out["valid"], out)
		# L2 reads a number as the store does: an amount in a number place stays shown, so the
		# model can name it to make it a question.
		values = [c["value"] for c in out["candidates"]]
		self.assertIn(9876543210, values)
		self.assertNotIn(builder_templates.HIDDEN, values)

	# M6
	def test_the_card_shows_apps_connector_actions_money_cap_steps_and_asks_first(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "money_cap", 25000)
		frappe.clear_document_cache(DOCTYPE, self.agent.name)
		card, _sealed, _token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template()}
		)
		self.assertEqual(card["money_cap"], "25000")
		self.assertIsInstance(card["apps"], list)
		self.assertIsInstance(card["connector_actions"], list)
		line = card["routines"][0]
		self.assertEqual(
			(line["steps"], line["ask_first"]),
			(2, bool(cint(frappe.db.get_value(ROUTINE, self.routine_name, "ask_first")))),
		)
		asked = self.propose(questions=[{"key": "cap", "text": "Spend at most?", "value": 25000}])
		self.assertTrue(asked["valid"], asked)
		card, _sealed, _token = self.parked(
			"save_agent",
			{
				"agent": self.agent.name,
				"template": self.template(
					questions=[{"key": "cap", "text": "Spend at most?", "value": 25000}]
				),
			},
		)
		self.assertEqual(card["money_cap"], builder_templates.MONEY_CAP_ASKED)

	# L1
	def test_a_short_value_is_refused_and_the_card_counts_each_place(self):
		out = self.propose(questions=[{"key": "x", "text": "X?", "value": "a"}])
		self.assertIn("The question x: its value must be at least 2 characters.", out["problems"])
		self.set_brief("List open notes. Warn at 20, and again at 20 more.")
		card, _sealed, _token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(questions=[QUESTION])}
		)
		self.assertIn("The instructions (2 times)", card["questions"][0]["where"])

	# L2
	def test_a_value_that_looks_private_is_never_shown_again(self):
		email = "ravi@example.com"
		self.set_brief(f"List open notes. Mail {email} when more than 20 are open.")
		question = {"key": "mail", "text": "Which address?", "value": email}
		out = self.propose(questions=[question])
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["questions"][0]["value"], builder_templates.HIDDEN)
		card, _sealed, _token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(questions=[question])}
		)
		self.assertEqual(card["questions"][0]["now"], builder_templates.HIDDEN)
		self.assertNotIn(email, json.dumps(card))
		self.assertNotIn(email, json.dumps(out))

	# L3
	def test_model_text_in_a_refusal_is_escaped(self):
		out = self.propose(routines=["<b>nope</b>"])
		self.assertNotIn("<b>", out["problems"][0])
		message = self.refused(
			"save_agent", {"agent": self.agent.name, "template": self.template(routines=["<b>nope</b>"])}
		)
		self.assertNotIn("<b>", message)

	# L5
	def test_braces_in_a_value_are_refused_and_run_time_placeholders_kept(self):
		out = self.propose(questions=[{"key": "x", "text": "X?", "value": "a{{b"}])
		self.assertIn("The question x: its value cannot hold {{.", out["problems"])
		self.set_brief("List open notes for {{today}}. Warn me when more than 20 are open today.")
		plan = self.plan(questions=[{"key": "day", "text": "Which day?", "value": "today"}])
		self.assertIn("{{today}}", plan.snapshot["agent"]["instructions"])
		self.assertIn("are open {{ask.day}}.", plan.snapshot["agent"]["instructions"])

	# A routine or a question changed after the card
	def test_a_routine_changed_after_the_card(self):
		_card, _sealed, token = self.parked(
			"save_agent", {"agent": self.agent.name, "template": self.template(questions=[QUESTION])}
		)
		self.set_step({"doctype": "Note", "fields": ["name", "title"], "limit": 20})
		result = self.confirm(token)
		self.assertFalse(result.get("ok"), result)
		self.assertIn("changed after the card", json.dumps(result, default=str))
		self.assertEqual(self.rows(), [])

	def test_the_sealed_call_is_still_a_fixed_point_with_every_new_field(self):
		self.set_brief("Use a firm tone. Warn me when more than 20 are open.")
		questions = [
			{
				"key": "tone",
				"text": "Which\u200b tone?",
				"value": "firm",
				"type": "choice",
				"choices": ["firm", " soft "],
			},
			{**QUESTION, "min": "1", "max": 500},
		]
		_card, sealed, token = self.parked(
			"save_agent",
			{
				"agent": self.agent.name,
				"template": self.template(summary="Warns\u200b.", questions=questions),
			},
		)
		with _as(OWNER):
			self.assertEqual(builder.precheck("save_agent", sealed), sealed)
		self.assertTrue(self.confirm(token)["ok"])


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
