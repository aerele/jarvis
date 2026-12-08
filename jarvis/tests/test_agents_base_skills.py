"""BASE-9: the J-Stack core base skills, their delivery to each agent, the caps, the site
switch and the fallback for a host that cannot take them.

Not run on this branch's worktree (the bench runs the test stack's checkout): run on a
throwaway test site, never on jarvis.localhost, agents.localhost or an admin site."""

from __future__ import annotations

import json
import re
import unittest
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import base_skills, contract
from jarvis.chat import agent_persona, user_agent_sync, user_agents
from jarvis.exceptions import AdminContractError
from jarvis.tests import test_agents_card as _card
from jarvis.tests._user_agent_helpers import DOCTYPE
from jarvis.tools import _tool_contract

NAMES = (
	"missing-facts",
	"handle-errors",
	"money-and-dates",
	"find-erp-data",
	"document-state",
	"drafting",
	"workflow",
	"chat-blocks",
	"company-knowledge",
	"teamwork",
)
ALWAYS = ("missing-facts", "handle-errors", "money-and-dates", "chat-blocks")
# The tool BASE-12 adds for teammates; not a Jarvis tool yet, so ``teamwork`` reaches no agent.
TEAMMATE_TOOL = "ask_agent"
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
OWN = {"skill_name": "late-fee", "description": "Wording for a late fee.", "body": "Be polite."}


def _known_tools() -> set[str]:
	"""Every Jarvis tool name (the cross-repo contract) plus the teammate tool."""
	return set(_tool_contract.load_contract()["tools"]) | {TEAMMATE_TOOL}


def _user_agent_tools() -> set[str]:
	"""What a user agent can hold that a base skill may lean on: the 12 core tools, memory,
	the file tools and the teammate tool (base design section 6)."""
	return {
		*user_agents.CORE_CHANGE,
		*user_agents.MEMORY_TOOLS,
		*user_agents.FILES_TOOLS,
		TEAMMATE_TOOL,
	}


def _tools_named(body: str, known: set[str]) -> set[str]:
	"""The tool names a body mentions: ``jarvis__<name>`` anywhere, a known name with an
	underscore anywhere, and a known one-word name in backticks (a bare ``query`` or
	``recall`` in prose is an ordinary word)."""
	found = set(re.findall(r"jarvis__([a-z0-9_]+)", body))
	found |= {w for w in re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", body) if w in known}
	found |= {w for w in re.findall(r"`([a-z][a-z0-9_]*)`", body) if w in known}
	return found


class TestBaseSkillFiles(unittest.TestCase):
	"""The files themselves: no site needed."""

	def test_ten_skills_in_the_fixed_order(self):
		self.assertEqual(tuple(s.name for s in base_skills.load()), NAMES)
		self.assertEqual(base_skills.ORDER, NAMES)

	def test_every_skill_parses_and_keeps_the_wire_rules(self):
		for skill in base_skills.load():
			with self.subTest(skill=skill.name):
				self.assertTrue(SLUG_RE.fullmatch(skill.name))
				self.assertTrue(SLUG_RE.fullmatch(skill.slug))
				self.assertTrue(skill.slug.startswith("base-"))
				self.assertTrue(contract.skill_name_ok(skill.slug))
				self.assertTrue(skill.description.strip())
				self.assertNotIn("\n", skill.description)
				self.assertLessEqual(len(skill.description), 300)
				self.assertTrue(skill.description.startswith("Use "), "a description says WHEN to use it")
				self.assertLessEqual(len(skill.body), base_skills.TARGET_BODY)
				self.assertLessEqual(len(skill.body), contract.MAX_OWN_SKILL_BODY)
				self.assertFalse(skill.body.startswith("---"), "the front matter is not sent")
				self.assertEqual(
					skill.wire(), {"slug": skill.slug, "description": skill.description, "body": skill.body}
				)

	def test_the_text_is_plain_and_self_contained(self):
		for skill in base_skills.load():
			text = skill.description + "\n" + skill.body
			with self.subTest(skill=skill.name):
				self.assertNotIn("—", text)  # em dash
				self.assertNotIn("–", text)  # en dash
				self.assertTrue(text.isascii(), "plain ASCII only")
				# Fleet writes only SKILL.md: no link to another file, no main-Jarvis files.
				self.assertIsNone(re.search(r"\]\((?!https?://)[^)]*\)", text))
				for word in ("AGENTS.md", "TOOLS.md", "File Box", "macro", "auto mode", "Aerele"):
					self.assertNotIn(word, text)

	def test_no_skill_names_a_tool_it_does_not_declare(self):
		known = _known_tools()
		for skill in base_skills.load():
			with self.subTest(skill=skill.name):
				named = _tools_named(skill.body + "\n" + skill.description, known)
				self.assertLessEqual(named, set(skill.tools), f"undeclared tools {named - set(skill.tools)}")
				self.assertLessEqual(set(skill.tools), known, "declares a tool that does not exist")

	def test_no_skill_leans_on_a_tool_a_user_agent_cannot_have(self):
		allowed = _user_agent_tools()
		for skill in base_skills.load():
			with self.subTest(skill=skill.name):
				self.assertLessEqual(set(skill.tools), allowed)

	def test_the_scan_catches_a_stray_tool(self):
		known = _known_tools()
		self.assertEqual(_tools_named("Call jarvis__send_email now.", known), {"send_email"})
		self.assertEqual(_tools_named("then resolve_links on it", known), {"resolve_links"})
		self.assertEqual(_tools_named("use `query` here", known), {"query"})
		self.assertEqual(_tools_named("a query in plain words", known), set())

	def test_twenty_own_skills_still_leave_room_for_every_base_skill(self):
		self.assertLessEqual(len(NAMES) + contract.MAX_OWN_SKILLS, contract.MAX_SKILLS)
		total = sum(len(s.body) for s in base_skills.load())
		self.assertLessEqual(total + contract.MAX_OWN_SKILLS_BODY_TOTAL, contract.MAX_SKILLS_BODY_TOTAL)

	def test_a_broken_file_is_refused(self):
		good = "---\nname: x\ndescription: Use it.\ntools: get_doc\n---\n\nBody\n"
		self.assertEqual(base_skills.parse(good, "x").tools, ("get_doc",))
		bad = {
			"no front matter": "Body only",
			"name differs from folder": good.replace("name: x", "name: y"),
			"no description": good.replace("description: Use it.", "description:"),
			"long description": good.replace("Use it.", "u" * 301),
			"bad tool": good.replace("get_doc", "Get Doc"),
			"repeated tool": good.replace("get_doc", "get_doc, get_doc"),
			"empty body": "---\nname: x\ndescription: Use it.\ntools:\n---\n\n",
			"bad slug": good.replace("name: x", "name: X_1"),
		}
		for why, text in bad.items():
			folder = "X_1" if why == "bad slug" else "x"
			with self.subTest(why), self.assertRaises(ValueError):
				base_skills.parse(text, folder)


class TestGating(unittest.TestCase):
	"""A skill follows its tools: an agent gets one only when it has every tool it names."""

	def slugs(self, tools):
		return [f["slug"] for f in base_skills.for_tools(tools)]

	def test_an_agent_with_no_tools_gets_the_always_on_skills(self):
		self.assertEqual(self.slugs([]), ["base-" + n for n in ALWAYS])

	def test_a_core_agent_with_memory_gets_all_but_teamwork(self):
		tools = [*user_agents.CORE_CHANGE, *user_agents.MEMORY_TOOLS]
		self.assertEqual(self.slugs(tools), ["base-" + n for n in NAMES if n != "teamwork"])

	def test_a_narrow_custom_agent_gets_only_what_its_tools_allow(self):
		self.assertEqual(
			self.slugs(["get_list", "get_doc"]),
			["base-" + n for n in NAMES if n in ALWAYS or n == "document-state"],
		)
		# reading tools without the changing ones: no drafting, no workflow
		got = self.slugs(list(user_agents.CORE_READ))
		self.assertIn("base-find-erp-data", got)
		self.assertNotIn("base-drafting", got)
		self.assertNotIn("base-workflow", got)
		# memory off: no company knowledge
		self.assertNotIn("base-company-knowledge", self.slugs(list(user_agents.CORE_CHANGE)))

	def test_teamwork_waits_for_the_teammate_tool(self):
		self.assertNotIn("base-teamwork", self.slugs([*user_agents.CORE_CHANGE, *user_agents.MEMORY_TOOLS]))
		self.assertIn("base-teamwork", self.slugs([TEAMMATE_TOOL]))

	def test_every_delivered_skill_names_only_tools_the_agent_has(self):
		known = _known_tools()
		for tools in (
			[],
			["get_list", "get_doc"],
			list(user_agents.CORE_READ),
			list(user_agents.CORE_CHANGE),
		):
			for f in base_skills.for_tools(tools):
				with self.subTest(tools=tools, skill=f["slug"]):
					self.assertLessEqual(_tools_named(f["body"], known), set(tools))


class TestFit(unittest.TestCase):
	def files(self, n, size=10):
		return [{"slug": f"base-s{i}", "description": "d", "body": "b" * size} for i in range(n)]

	def test_everything_fits_beside_a_few_own_skills(self):
		kept, left_out = base_skills.fit(
			{"skills": ["own-a"], "skill_files": [{"body": "x"}]}, self.files(10)
		)
		self.assertEqual((len(kept), left_out), (10, []))

	def test_own_skills_win_on_the_name_cap(self):
		own = {"skills": [f"own-{i}" for i in range(30)], "skill_files": []}
		kept, left_out = base_skills.fit(own, self.files(5))
		self.assertEqual([f["slug"] for f in kept], ["base-s0", "base-s1"])
		self.assertEqual(left_out, ["base-s2", "base-s3", "base-s4"])

	def test_own_skills_win_on_the_text_cap(self):
		own = {"skills": ["own-a"], "skill_files": [{"body": "x" * (contract.MAX_SKILLS_BODY_TOTAL - 15)}]}
		kept, left_out = base_skills.fit(own, self.files(3))
		self.assertEqual(([f["slug"] for f in kept], left_out), (["base-s0"], ["base-s1", "base-s2"]))


class TestSiteSwitch(FrappeTestCase):
	def test_missing_means_on_and_plain_off_words_mean_off(self):
		cases = [(None, True), (1, True), ("1", True), (True, True), (0, False), ("0", False)]
		cases += [(False, False), ("off", False), ("No", False)]
		for value, on in cases:
			conf = {} if value is None else {base_skills.CONF_KEY: value}
			with self.subTest(value=value), patch.dict(frappe.conf, conf):
				if value is None:
					frappe.conf.pop(base_skills.CONF_KEY, None)
				self.assertIs(base_skills.delivery_on(), on)


class BaseSkillCase(_card.AgentCardCase):
	"""The agent card fixtures (a model pool, the flag on) with base skills switched on."""

	def setUp(self):
		super().setUp()
		self.base_skills_on.return_value = True

	def core_agent(self, **values):
		values.setdefault("memory_enabled", 1)
		return self.make_agent(tools_json="[]", ability_level=user_agents.LEVEL_CHANGE, enabled=1, **values)

	def entry(self, agent):
		return next(e for e in user_agent_sync.build_payload() if e["id"] == agent.agent_id)

	def state(self, agent):
		return frappe.db.get_value(
			DOCTYPE, agent.name, ["sync_status", "sync_error", "sync_error_message"], as_dict=True
		)

	def run_sync(self, push):
		# A refused push ends in ``frappe.db.rollback()``: unpatched, it would undo this test's
		# agent row before the failure is recorded on it.
		with (
			patch("jarvis.admin_client.post_push_user_agents", side_effect=push),
			patch.object(frappe.db, "commit"),
			patch.object(frappe.db, "rollback"),
		):
			user_agent_sync.run_sync()


class TestDelivery(BaseSkillCase):
	def test_a_core_agent_gets_its_base_skills_after_its_own(self):
		agent = self.core_agent(own_skills=[OWN])
		entry = self.entry(agent)
		expected = [f["slug"] for f in base_skills.for_tools(user_agents.effective_tools(self.row(agent)))]
		self.assertIn("base-drafting", expected)
		self.assertEqual(entry["skills"], ["own-late-fee", *expected])
		self.assertEqual([f["slug"] for f in entry["skill_files"]], entry["skills"])
		self.assertIn(agent_persona.SKILLS_LINE, entry["body"])

	def test_an_agent_without_own_skills_gets_the_keys_and_the_line(self):
		entry = self.entry(self.core_agent())
		self.assertTrue(all(s.startswith("base-") for s in entry["skills"]))
		self.assertIn(agent_persona.SKILLS_LINE, entry["body"])

	def test_every_pushed_base_skill_names_only_tools_the_agent_has(self):
		agent = self.core_agent(memory_enabled=0)
		tools = set(user_agents.effective_tools(self.row(agent)))
		entry = self.entry(agent)
		self.assertNotIn("base-company-knowledge", entry["skills"])
		for f in entry["skill_files"]:
			with self.subTest(skill=f["slug"]):
				self.assertLessEqual(_tools_named(f["body"], _known_tools()), tools)

	def test_the_site_switch_off_sends_the_push_as_before(self):
		agent = self.core_agent()
		self.base_skills_on.return_value = False
		entry = self.entry(agent)
		self.assertNotIn("skills", entry)
		self.assertNotIn("skill_files", entry)
		self.assertNotIn("SKILL.md", entry["body"])

	def test_an_unreadable_skill_file_fails_no_push(self):
		agent = self.core_agent(own_skills=[OWN])
		with patch.object(base_skills, "for_tools", side_effect=ValueError("broken")):
			entry = self.entry(agent)
		self.assertEqual(entry["skills"], ["own-late-fee"])

	def test_no_room_leaves_base_skills_out_and_says_so(self):
		agent = self.core_agent(own_skills=[OWN], synced=False)
		with patch.object(contract, "MAX_SKILLS", 3):
			entry = self.entry(agent)
			self.assertEqual(len(entry["skills"]), 3)
			self.assertEqual(entry["skills"][0], "own-late-fee")
			calls = []
			self.run_sync(lambda user_agents: calls.append(user_agents) or {"user_agents": [agent.agent_id]})
		state = self.state(agent)
		self.assertEqual((state.sync_status, state.sync_error), ("Synced", "base_skills_left_out"))
		self.assertTrue(state.sync_error_message.endswith("."))

	def row(self, agent):
		return frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True)


class TestOlderHost(BaseSkillCase):
	"""An older host refuses a push that carries base skills: the push goes again without
	them, own skills kept, and the agent runs (Synced with a note)."""

	def refusing(self, calls, code, refuse):
		def push(user_agents):
			calls.append(json.loads(json.dumps(user_agents)))
			if any(refuse(e) for e in user_agents):
				raise AdminContractError("no", code=code)
			return {"user_agents": [e["id"] for e in user_agents]}

		return push

	@staticmethod
	def has_base(entry):
		return any(s.startswith("base-") for s in entry.get("skills") or [])

	def test_no_prefix_capability_sends_again_without_base_skills(self):
		with_own = self.core_agent(agent_name="With own", own_skills=[OWN], synced=False)
		plain = self.core_agent(agent_name="Plain", synced=False)
		calls = []
		self.run_sync(self.refusing(calls, "user_agent_skill_prefixes_unsupported", self.has_base))
		self.assertEqual(len(calls), 2)
		self.assertTrue(all(self.has_base(e) for e in calls[0]))
		second = {e["id"]: e for e in calls[1]}
		self.assertEqual(second[with_own.agent_id]["skills"], ["own-late-fee"])
		self.assertIn(agent_persona.SKILLS_LINE, second[with_own.agent_id]["body"])
		self.assertNotIn("skills", second[plain.agent_id])
		self.assertNotIn("SKILL.md", second[plain.agent_id]["body"])
		for agent in (with_own, plain):
			state = self.state(agent)
			with self.subTest(agent=agent.agent_name):
				self.assertEqual(
					(state.sync_status, state.sync_error), ("Synced", "user_agent_skill_prefixes_unsupported")
				)
				self.assertIn("runs without them", state.sync_error_message)
				self.assertTrue(user_agents.is_ready(frappe._dict(enabled=1, sync_status=state.sync_status)))

	def test_no_skill_files_capability_keeps_plain_agents_running(self):
		plain = self.core_agent(synced=False)
		calls = []
		self.run_sync(
			self.refusing(calls, "user_agent_skill_files_unsupported", lambda e: "skill_files" in e)
		)
		self.assertEqual(len(calls), 2)
		self.assertNotIn("skill_files", calls[1][0])
		self.assertEqual(self.state(plain).sync_status, "Synced")

	def test_a_host_without_skills_fails_only_the_agent_that_needs_them(self):
		plain = self.core_agent(agent_name="Plain", synced=False)
		modelled = self.core_agent(agent_name="Modelled", synced=False, model_ref="openai-codex/gpt-5.1")
		calls = []
		self.run_sync(
			self.refusing(calls, "user_agents_unsupported_fleet", lambda e: "model" in e or "skills" in e)
		)
		self.assertEqual(len(calls), 3)  # with base, without base, without the model
		self.assertFalse(any("skills" in e or "model" in e for e in calls[-1]))
		self.assertEqual(self.state(plain).sync_status, "Synced")
		state = self.state(modelled)
		self.assertEqual((state.sync_status, state.sync_error), ("Failed", "user_agents_unsupported_fleet"))

	def test_a_refusal_that_is_not_about_base_skills_still_fails(self):
		agent = self.core_agent(own_skills=[OWN], synced=False)
		calls = []
		self.run_sync(self.refusing(calls, "user_agent_skill_prefixes_unsupported", lambda e: True))
		self.assertEqual(len(calls), 2)  # one retry without base skills, then it stops
		state = self.state(agent)
		self.assertEqual(
			(state.sync_status, state.sync_error), ("Failed", "user_agent_skill_prefixes_unsupported")
		)

	def test_without_base_skills_a_refusal_has_nothing_to_strip(self):
		self.base_skills_on.return_value = False
		agent = self.core_agent(synced=False)
		calls = []
		self.run_sync(self.refusing(calls, "user_agent_skill_prefixes_unsupported", lambda e: True))
		self.assertEqual(len(calls), 1)
		self.assertEqual(self.state(agent).sync_status, "Failed")
