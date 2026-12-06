"""The stacks lint context reads the platform from its real sources (wave 3, track A3).

``FRAMEWORK_VERSION`` has one home (``jarvis.agents.contract``); the ready calculations come from
their registry (``jarvis.agents.calculations``) and the base skill slugs from the base skill files
(``jarvis.agents.base_skills``), never from hand-kept lists.
"""

from __future__ import annotations

from unittest.mock import patch

from frappe.tests.utils import FrappeTestCase

from jarvis.agents import base_skills, calculations, contract
from jarvis.agents.stacks import env, model


class TestStacksEnv(FrappeTestCase):
	def test_the_framework_version_has_one_value(self):
		self.assertEqual(contract.FRAMEWORK_VERSION, "1.0.0")
		# ``stacks/model.py`` still holds a copy until it imports this one (OPEN for track E).
		self.assertEqual(model.FRAMEWORK_VERSION, contract.FRAMEWORK_VERSION)

	def test_known_calculations_are_the_registry(self):
		known = env.known_calculations()
		self.assertEqual(set(known), set(calculations.CALCULATIONS))
		self.assertEqual(set(known.values()), {"1.0.0"})

	def test_a_calculation_with_its_own_since_keeps_it(self):
		later = calculations.CALCULATIONS["percent_change"]
		with patch.dict(
			calculations.CALCULATIONS,
			{"percent_change": type("C", (), {"since": "1.2.0", "name": later.name})()},
		):
			self.assertEqual(env.known_calculations()["percent_change"], "1.2.0")

	def test_base_skill_slugs_are_the_base_files_in_their_pushed_form(self):
		slugs = env.base_skill_slugs()
		self.assertEqual(slugs, [contract.BASE_SKILL_PREFIX + name for name in base_skills.ORDER])
		for slug in slugs:
			self.assertTrue(contract.skill_name_ok(slug), slug)

	def test_a_broken_base_skill_folder_leaves_the_list_empty_not_the_lint_broken(self):
		with patch.object(base_skills, "load", side_effect=ValueError("bad front matter")):
			self.assertEqual(env.base_skill_slugs(), [])

	def test_the_site_context_uses_them(self):
		ctx = env.site_context(private_names=False)
		self.assertEqual(ctx.framework_version, contract.FRAMEWORK_VERSION)
		self.assertEqual(ctx.calculations, env.known_calculations())
		self.assertTrue(set(env.base_skill_slugs()) <= ctx.taken_slugs)
