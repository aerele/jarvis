"""An agent's own skills: the rules, the push keys, the AGENTS.md line and the migration patch.

Not run on this branch's worktree (the bench runs the test stack's checkout): run on a
throwaway test site, never on jarvis.localhost, agents.localhost or an admin site."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.agents import contract, own_skills
from jarvis.chat import agent_persona, user_agent_sync
from jarvis.patches import v2_37_agent_own_skills as patch_mod
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, RUNTIME_WORD, UserAgentCase, _as

SKILL = "Jarvis Custom Skill"
CHILD = "Jarvis User Agent Skill"
ROW = {"skill_name": "late-fee", "description": "Wording for a late fee.", "body": "# Late fee\nBe polite."}


class TestOwnSkillRules(UserAgentCase):
	def test_slugify(self):
		self.assertEqual(own_skills.slugify("  Payment_Reminder  v2! "), "payment-reminder-v2")
		self.assertEqual(own_skills.slugify("a -- b"), "a-b")
		self.assertEqual(own_skills.slugify("!!"), "")

	def test_clean_row_tidies_and_refuses(self):
		row = own_skills.clean_row({"name": "Late Fee", "description": "a\n b ", "body": " text "})
		self.assertEqual((row["skill_name"], row["description"], row["body"]), ("late-fee", "a b", "text"))
		for bad in (
			{"name": "", "description": "d", "body": "b"},
			{"name": "a" * 61, "description": "d", "body": "b"},
			{"name": "a", "description": "", "body": "b"},
			{"name": "a", "description": "d" * 301, "body": "b"},
			{"name": "a", "description": "d", "body": ""},
			{"name": "a", "description": "d", "body": "b" * (contract.MAX_OWN_SKILL_BODY + 1)},
		):
			with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError):
				own_skills.clean_row(bad)

	def test_the_caps_match_admin_and_fleet(self):
		# contract 1.71 (SKW-3): 32 names per agent, 20 own, 8 per stack, 400,000 characters
		self.assertEqual(
			(contract.MAX_SKILLS, contract.MAX_OWN_SKILLS, contract.MAX_STACK_SKILLS),
			(32, 20, 8),
		)
		self.assertEqual(contract.MAX_SKILLS_BODY_TOTAL, 400000)

	def test_the_set_is_checked_as_a_whole(self):
		one = own_skills.clean_row(ROW)
		with self.assertRaises(frappe.ValidationError):
			own_skills.check_set([one, one])
		many = [{**one, "skill_name": f"s{n}"} for n in range(contract.MAX_OWN_SKILLS + 1)]
		with self.assertRaises(frappe.ValidationError):
			own_skills.check_set(many)
		big = [{**one, "skill_name": f"s{n}", "body": "b" * 20000} for n in range(11)]
		with self.assertRaises(frappe.ValidationError):
			own_skills.check_set(big)

	def test_an_exact_repeat_is_dropped_but_two_different_skills_under_one_name_fail(self):
		one = own_skills.clean_row(ROW)
		self.assertEqual(own_skills._drop_exact_repeats([one, dict(one)]), [one])
		other = {**one, "body": one["body"] + " (changed)"}
		with self.assertRaises(frappe.ValidationError):
			own_skills.check_set(own_skills._drop_exact_repeats([one, other]))

	def test_push_keys_only_for_an_agent_with_skills(self):
		self.assertEqual(own_skills.push_keys(frappe._dict(own_skills=[])), {})
		keys = own_skills.push_keys(frappe._dict(own_skills=[ROW]))
		self.assertEqual(keys["skills"], ["own-late-fee"])
		self.assertEqual(
			keys["skill_files"],
			[{"slug": "own-late-fee", "description": ROW["description"], "body": ROW["body"]}],
		)

	def test_the_read_line_is_in_the_body_only_with_skills(self):
		row = frappe._dict(agent_name="A", instructions="Help.", agent_id="x")
		with_skills = user_agent_sync.body_for(frappe._dict(row, own_skills=[ROW]))
		self.assertIn(agent_persona.SKILLS_LINE, with_skills)
		self.assertNotIn("SKILL.md", user_agent_sync.body_for(row))

	def test_the_read_line_names_the_exact_reader_and_the_relative_path(self):
		# UX-1: on the Claude CLI runtime the model called a missing plain `read` twice before
		# tool search gave it the real name. The line names both and the file's relative path.
		line = agent_persona.SKILLS_LINE
		self.assertIn("`read`", line)
		self.assertIn(f"`{agent_persona.READER_TOOL_ID}`", line)
		self.assertEqual(agent_persona.READER_TOOL_ID, f"mcp__{RUNTIME_WORD}__read")
		self.assertIn("tool search", line)
		self.assertIn("skills/<name>/SKILL.md", line)
		self.assertLessEqual(len(line), 160)
		self.assertNotIn("\n", line)

	def test_saving_changed_skills_marks_the_agent_pending_and_asks_for_a_push(self):
		agent = self.make_agent(own_skills=[ROW])
		self.sync.reset_mock()
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, agent.name)
			doc.own_skills[0].body = "Changed."
			doc.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "sync_status"), "Pending")
		self.sync.assert_called()


class TestOwnSkillsPatch(UserAgentCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(self.wipe)
		self.wipe()

	def wipe(self):
		frappe.set_user("Administrator")
		frappe.db.delete(CHILD)
		for name in frappe.get_all(SKILL, filters={"skill_name": ["like", "osp-%"]}, pluck="name"):
			frappe.delete_doc(SKILL, name, force=True, ignore_permissions=True)

	def skill(self, slug, owner=OWNER):
		with _as(owner):
			return (
				frappe.get_doc(
					{
						"doctype": SKILL,
						"skill_name": slug,
						"description": "About " + slug,
						"instructions": "Steps of " + slug,
						"scope": "User",
						"enabled": 1,
					}
				)
				.insert()
				.name
			)

	def test_names_become_copies_and_unreadable_ones_are_skipped(self):
		docname = self.skill("osp-mine")
		self.skill("osp-theirs", owner=OTHER)
		agent = self.make_agent(skills_json='["osp-mine", "osp-theirs", "osp-gone"]')
		patch_mod.execute()
		rows = frappe.get_all(
			CHILD, filters={"parent": agent.name}, fields=["skill_name", "description", "body", "copied_from"]
		)
		self.assertEqual(
			[(r.skill_name, r.description, r.body, r.copied_from) for r in rows],
			[("osp-mine", "About osp-mine", "Steps of osp-mine", docname)],
		)
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "sync_status"), "Pending")
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "skills_json"), agent.skills_json)

	def test_running_again_changes_nothing(self):
		self.skill("osp-mine")
		agent = self.make_agent(skills_json='["osp-mine"]')
		patch_mod.execute()
		frappe.db.set_value(CHILD, {"parent": agent.name}, "body", "Edited by the owner.")
		patch_mod.execute()
		self.assertEqual(frappe.db.get_value(CHILD, {"parent": agent.name}, "body"), "Edited by the owner.")

	def test_copied_from_takes_the_name_find_skills_shows(self):
		# find_skills and get_skill hand the model the skill_name, never the DocType name.
		docname = self.skill("osp-tone")
		with _as(OWNER):
			rows = own_skills.rows_from([{"name": "tone", "copied_from": "osp-tone"}])
		self.assertEqual(rows[0]["copied_from"], docname, "the stored link is the DocType name")
		self.assertEqual(rows[0]["body"], "Steps of osp-tone")
		with _as(OWNER):
			self.assertEqual(own_skills.copy_of(docname=docname)["copied_from"], docname)
			self.assertEqual(own_skills.copy_of(docname="OSP-Tone")["copied_from"], docname)

	def test_missing_unreadable_and_held_skills_get_one_sentence(self):
		self.skill("osp-theirs", owner=OTHER)
		held = self.skill("osp-held")
		frappe.db.set_value(SKILL, held, "admin_hold", 1)
		for ref in ("osp-gone", "osp-theirs", "osp-held", held):
			with self.subTest(ref=ref), _as(OWNER):
				with self.assertRaises(frappe.ValidationError) as caught:
					own_skills.copy_of(docname=ref)
				self.assertIn(
					f"The skill {ref} is not on this site, or you cannot read it.", str(caught.exception)
				)

	def test_the_persons_own_skill_wins_over_another_readable_one(self):
		found = [
			frappe._dict(name="SK-b", owner=OTHER, skill_name="osp-dup", description="b", instructions="B"),
			frappe._dict(name="SK-a", owner=OWNER, skill_name="osp-dup", description="a", instructions="A"),
		]
		with (
			_as(OWNER),
			patch.object(own_skills.frappe, "get_list", return_value=found) as listed,
			patch.object(own_skills.card, "held_skill_names", return_value=set()),
		):
			self.assertEqual(own_skills.copy_of(docname="osp-dup")["copied_from"], "SK-a")
		# Read through the permission filter, in a stable order.
		self.assertEqual(listed.call_args.kwargs["order_by"], "creation asc, name asc")
		with (
			_as(OWNER),
			patch.object(own_skills.frappe, "get_list", return_value=found[:1]),
			patch.object(own_skills.card, "held_skill_names", return_value=set()),
		):
			self.assertEqual(own_skills.copy_of(docname="osp-dup")["copied_from"], "SK-b")


class TestFrontMatterAndSchema(UserAgentCase):
	def test_a_leading_front_matter_block_is_stripped(self):
		text = "---\nname: x\ndescription: y\n---\n\n# Steps\nDo it.\n---\nnot a header"
		row = own_skills.clean_row({"name": "a", "description": "d", "body": text})
		self.assertEqual(row["body"], "# Steps\nDo it.\n---\nnot a header")
		self.assertEqual(own_skills.strip_front_matter("No header\n---\nx"), "No header\n---\nx")
		self.assertEqual(own_skills.strip_front_matter("---\nunclosed"), "---\nunclosed")

	def test_a_body_that_is_only_front_matter_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			own_skills.clean_row({"name": "a", "description": "d", "body": "---\nname: x\n---\n"})

	def test_the_tools_accept_the_object_shape_and_the_guide_names_it(self):
		import inspect

		from jarvis.agents import builder
		from jarvis.tools import propose_agent, save_agent

		item = {"name": "late-fee", "description": "d", "body": "b", "copied_from": "x"}
		for tool in (propose_agent.propose_agent, save_agent.save_agent):
			inspect.signature(tool).bind(agent_name="A", skills=[item])
			self.assertIn("copied_from", tool.__doc__)
		self.assertIn("copied_from", builder.guide_text())
		self.assertLess(len(builder.guide_text()), 8000)


def _src(slug, **over):
	return {"slug": slug, "description": "About " + slug, "body": "Steps of " + slug, **over}


class TestSkillSources(FrappeTestCase):
	"""Contract 1.71: other skill sources (base-, stk-<stack>-) merged into the push keys."""

	@patch("jarvis.agents.base_skills.delivery_on", return_value=False)
	def test_the_push_is_byte_identical_without_other_sources(self, _base_off):
		row = frappe._dict(enabled=1, model_ref="openai/gpt-5.1", own_skills=[ROW])
		self.assertEqual(user_agent_sync._extra_skill_sources(row), [])
		before = {"model": "openai/gpt-5.1", **own_skills.push_keys(row)}
		self.assertEqual(json.dumps(user_agent_sync._framework_keys(row)), json.dumps(before))
		bare = frappe._dict(enabled=1, own_skills=[])
		self.assertEqual(user_agent_sync._framework_keys(bare), {})
		keys = own_skills.push_keys(row)
		self.assertIs(user_agent_sync.merge_skill_files(keys, "base-", []), keys)

	def test_other_sources_are_appended_after_the_own_skills(self):
		keys = own_skills.push_keys(frappe._dict(own_skills=[ROW]))
		merged = user_agent_sync.merge_skill_files(keys, "base-", [_src("base-find-erp-data")])
		merged = user_agent_sync.merge_skill_files(
			merged, contract.stack_skill_prefix("finance"), [_src("stk-finance-gst-check")]
		)
		self.assertEqual(merged["skills"], ["own-late-fee", "base-find-erp-data", "stk-finance-gst-check"])
		self.assertEqual([f["slug"] for f in merged["skill_files"]], merged["skills"])
		self.assertEqual(merged["skill_files"][1], _src("base-find-erp-data"))
		# an agent with no own skills still gets the keys, in the usual order
		only = user_agent_sync.merge_skill_files({}, "base-", [_src("base-core")])
		self.assertEqual(list(only), ["skills", "skill_files"])

	def test_a_base_only_agent_gets_the_keys(self):
		row = frappe._dict(enabled=1, own_skills=[])
		with patch.object(
			user_agent_sync, "_extra_skill_sources", return_value=[("base-", [_src("base-core")])]
		):
			keys = user_agent_sync._framework_keys(row)
		self.assertEqual(keys["skills"], ["base-core"])

	def test_a_file_that_breaks_the_wire_rules_is_refused(self):
		bad = {
			"own- is not another source": ("own-", [_src("own-x")]),
			"tpl- is reserved": ("tpl-", [_src("tpl-x")]),
			"a stack prefix needs a one-segment key": ("stk-a-b-", [_src("stk-a-b-x")]),
			"slug without the prefix": ("base-", [_src("x")]),
			"slug that is only the prefix": ("base-", [_src("base-")]),
			"upper case": ("base-", [_src("base-X")]),
			"repeat": ("base-", [_src("base-x"), _src("base-x")]),
			"two-line description": ("base-", [_src("base-x", description="a\nb")]),
			"empty body": ("base-", [_src("base-x", body=" ")]),
			"body too long": ("base-", [_src("base-x", body="b" * (contract.MAX_OWN_SKILL_BODY + 1))]),
			"9 of one stack": ("stk-finance-", [_src(f"stk-finance-s{n}") for n in range(9)]),
			"over 32 names": ("base-", [_src(f"base-s{n}") for n in range(33)]),
		}
		for name, (prefix, files) in bad.items():
			with self.subTest(name), self.assertRaises(ValueError):
				user_agent_sync.merge_skill_files({}, prefix, files)
		with self.assertRaises(ValueError):
			contract.stack_skill_prefix("aerele.finance")
		self.assertEqual(contract.stack_skill_prefix("finance"), "stk-finance-")

	def test_the_text_cap_counts_every_source(self):
		own = {
			"skills": [f"own-s{n}" for n in range(20)],
			"skill_files": [
				{"slug": f"own-s{n}", "description": "d", "body": "b" * 20000} for n in range(20)
			],
		}
		with self.assertRaises(ValueError):
			user_agent_sync.merge_skill_files(own, "base-", [_src("base-x")])
