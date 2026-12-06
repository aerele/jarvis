"""TPL-1: the shape of every agent's AGENTS.md (TPLD 0a, 0b, TQ2, TQ5).

The framework (house rules and the rest), then the brief in four headings (anti-jobs first),
then the owner's company notes. The free text of an older agent goes out unchanged."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import agent_persona, user_agent_sync, user_agents
from jarvis.tests._user_agent_helpers import DOCTYPE, OWNER, UserAgentCase, _as
from jarvis.tests.test_agents_self_knowledge import SiteOffers, stand_in

BRIEF = """## Job
Find overdue sales invoices and write reminders.

## Voice
Warm, short, no threats.

## Anti-jobs
Never promise a discount. Never change an invoice.

## First run
Ask the reminder tone, then show this week's overdue list."""


def body_of(row, skills: bool = False) -> str:
	tools = user_agents.effective_tools(row)
	computer = set(user_agents.COMPUTER_TOOLS) <= set(tools)
	return agent_persona.compose(row, tools=tools, computer=computer, web="search", skills=skills, goals=True)


class TestBriefShape(FrappeTestCase):
	def test_free_text_goes_out_unchanged(self):
		for text in ("Owner text.", "Help with sales.\nJob: chase invoices.", "# Notes\nkeep it short"):
			with self.subTest(text=text):
				self.assertEqual(
					agent_persona.owner_text(stand_in(instructions=text)), agent_persona.OWNER_HEAD + text
				)
				self.assertIsNone(agent_persona.parse_brief(text))

	def test_the_four_headings_go_out_anti_jobs_first(self):
		text = agent_persona.owner_text(stand_in(instructions=BRIEF))
		self.assertNotIn(agent_persona.OWNER_HEAD, text)
		heads = [text.index("## " + head) for head in agent_persona.BRIEF_HEADINGS]
		self.assertEqual(heads, sorted(heads))
		self.assertTrue(text.startswith("## Anti-jobs\nNever promise a discount."))
		self.assertIn("## First run\nAsk the reminder tone", text)

	def test_a_heading_may_have_any_case_a_colon_and_lead_text(self):
		brief = agent_persona.parse_brief("Lead line.\n### JOB:\nChase.\n# anti-jobs\nNo discounts.")
		self.assertEqual(
			brief,
			{agent_persona.BRIEF_ANTI_JOBS: "No discounts.", agent_persona.BRIEF_JOB: "Lead line.\nChase."},
		)
		# Voice and first run are optional: an empty part has no heading.
		text = agent_persona.brief_text(stand_in(instructions="## Job\nChase."))
		self.assertEqual(text, "## Job\nChase.")

	def test_the_builder_helper_reads_back(self):
		text = agent_persona.brief_markdown(
			job="Chase.", anti_jobs="No discounts.", voice=" ", first_run="Ask."
		)
		self.assertEqual(text, "## Anti-jobs\nNo discounts.\n\n## Job\nChase.\n\n## First run\nAsk.")
		self.assertEqual(
			agent_persona.parse_brief(text),
			{"Anti-jobs": "No discounts.", "Job": "Chase.", "First run": "Ask."},
		)

	def test_company_notes_come_last_and_never_loosen_an_anti_job(self):
		row = stand_in(instructions=BRIEF, company_notes="  We sell in INR only.  ")
		text = agent_persona.owner_text(row)
		self.assertTrue(text.endswith(agent_persona.COMPANY_NOTES_HEAD + "We sell in INR only."))
		self.assertIn("never loosen an anti-job", agent_persona.COMPANY_NOTES_HEAD)
		self.assertLess(text.index("## First run"), text.index("## Company notes"))
		self.assertNotIn("Company notes", agent_persona.owner_text(stand_in(company_notes="   ")))
		legacy = agent_persona.owner_text(stand_in(instructions="Owner text.", company_notes="INR."))
		self.assertEqual(
			legacy, agent_persona.OWNER_HEAD + "Owner text.\n\n" + agent_persona.COMPANY_NOTES_HEAD + "INR."
		)

	def test_the_body_order_is_framework_skills_line_brief_notes(self):
		row = stand_in(instructions=BRIEF, company_notes="INR.")
		with SiteOffers(computer_on=False):
			body = body_of(row, skills=True)
			tools = user_agents.effective_tools(row)
			computer = set(user_agents.COMPUTER_TOOLS) <= set(tools)
			framework = agent_persona.framework(row, tools=tools, computer=computer, web="search", goals=True)
		self.assertTrue(body.startswith(framework))
		order = [
			body.index(agent_persona.HOUSE_RULES),
			body.index(agent_persona.SKILLS_LINE),
			body.index("## Anti-jobs"),
			body.index("## Company notes"),
		]
		self.assertEqual(order, sorted(order))

	def test_the_caps_of_the_owner_part(self):
		long_job = "## Job\n" + "x" * agent_persona.BRIEF_CAP
		self.assertEqual(
			agent_persona.owner_part_problems(long_job),
			[f"The brief can be at most {agent_persona.BRIEF_CAP} characters."],
		)
		self.assertEqual(agent_persona.owner_part_problems(BRIEF, "n" * agent_persona.COMPANY_NOTES_CAP), [])
		self.assertEqual(
			agent_persona.owner_part_problems("x" * 5000, "n" * (agent_persona.COMPANY_NOTES_CAP + 1)),
			[f"The company notes can be at most {agent_persona.COMPANY_NOTES_CAP} characters."],
		)

	def test_the_fullest_body_fits_the_template_total(self):
		# TPLD 0a: base 6,000 + brief 1,500 + company notes 2,000 (+ apps 2,500 + teammates 600 later)
		# is about 12,600, under the 20,000 the runtime and fleet take.
		brief = agent_persona.brief_markdown(job="j" * 1400, anti_jobs="a" * 50)
		row = stand_in(
			instructions=brief,
			company_notes="n" * agent_persona.COMPANY_NOTES_CAP,
			computer=1,
			telegram_enabled=1,
			files_enabled=1,
		)
		with SiteOffers():
			body = body_of(row, skills=True)
		self.assertEqual(agent_persona.owner_part_problems(brief, row.company_notes), [])
		self.assertLessEqual(len(body), agent_persona.FRAMEWORK_CEILING + 200 + 1500 + 100 + 2000)
		self.assertLess(len(body), user_agent_sync.MAX_BODY)


class TestBriefOnTheAgent(UserAgentCase):
	def test_a_long_brief_or_long_notes_are_refused_on_save(self):
		with self.assertRaises(frappe.ValidationError):
			self.make_agent(instructions="## Job\n" + "x" * agent_persona.BRIEF_CAP)
		with self.assertRaises(frappe.ValidationError):
			self.make_agent(company_notes="n" * (agent_persona.COMPANY_NOTES_CAP + 1))
		# Free text keeps the old instructions cap.
		self.make_agent(instructions="x" * 5000)

	def test_an_older_long_brief_still_saves_its_other_settings(self):
		agent = self.make_agent(agent_name="Old brief")
		long_brief = "## Job\n" + "x" * agent_persona.BRIEF_CAP
		frappe.db.set_value(DOCTYPE, agent.name, "instructions", long_brief)
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, agent.name)
			doc.memory_enabled = 0
			doc.save()
			doc.instructions = long_brief + " more"
			with self.assertRaises(frappe.ValidationError):
				doc.save()

	def test_the_notes_reach_the_pushed_body_and_a_change_asks_for_a_push(self):
		agent = self.make_agent(instructions=BRIEF, company_notes="We sell in INR only.", enabled=1)
		with patch.object(user_agent_sync.card, "models_offered", return_value=[]):
			entry = next(e for e in user_agent_sync.build_payload() if e["id"] == agent.agent_id)
		self.assertTrue(entry["body"].endswith("We sell in INR only."))
		self.assertIn("## Anti-jobs\nNever promise a discount.", entry["body"])
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, agent.name)
			doc.company_notes = "We sell in USD too."
			doc.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "sync_status"), "Pending")
