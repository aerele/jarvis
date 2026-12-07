"""Site templates, TPL-2 left L4: the AgentDTO's ``made_from`` ("Made from <template>").

The owner of an agent made from a site template sees the template's name and version in the
agent settings. The name is shown only while the owner can still read the template. Nothing is
committed."""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.agents import card
from jarvis.agents.site_templates import sharing, store
from jarvis.tests import test_agents_templates_store as base
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as

TEMPLATE = sharing.TEMPLATE


class TestMadeFrom(base.TemplateCase):
	def setUp(self):
		super().setUp()
		# What ``test_agents_card.AgentCardCase`` patches, so the card builds as it does there.
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self._start(
			patch(
				"jarvis.triggers.llm_task_client.pool_model_refs",
				return_value=[{"provider": "anthropic", "model": "claude-sonnet-5"}],
			)
		)
		self._start(patch("jarvis.chat.user_agents.browser_switch_on", return_value=True))

	def stamped(self, template, owner=OWNER, version=2):
		agent = self.make_agent(owner, agent_name=f"From {template.template_name} {version}")
		frappe.db.set_value(
			DOCTYPE, agent.name, {"template_id": template.template_id, "template_version": version}
		)
		return agent

	def dto(self, agent, user=OWNER):
		row = frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True)
		with _as(user):
			return card.agent_dto(row, user)

	def test_the_owner_sees_the_template_name_and_the_version_it_was_made_at(self):
		template = self.make()
		agent = self.stamped(template, version=3)
		self.assertEqual(self.dto(agent)["made_from"], {"name": template.template_name, "version": 3})

	def test_an_agent_not_made_from_a_template_has_none(self):
		agent = self.make_agent()
		dto = self.dto(agent)
		self.assertIn("made_from", dto)
		self.assertIsNone(dto["made_from"])

	def test_a_template_that_is_gone_keeps_the_version_and_gives_no_name(self):
		template = self.make()
		agent = self.stamped(template)
		with _as(OWNER):
			store.delete(OWNER, template.name)
		self.assertEqual(self.dto(agent)["made_from"], {"name": "", "version": 2})

	def test_a_template_unshared_from_its_recipient_gives_no_name(self):
		template = self.make()
		self.share(template.name, [{"principal_type": "User", "principal": base.STRANGER}])
		agent = self.stamped(template, base.STRANGER)
		self.assertEqual(
			self.dto(agent, base.STRANGER)["made_from"], {"name": template.template_name, "version": 2}
		)
		with _as(OWNER):
			store.set_access(OWNER, template.name, sharing.PRIVATE, [])
		self.assertEqual(self.dto(agent, base.STRANGER)["made_from"], {"name": "", "version": 2})

	def test_a_person_who_is_not_the_owner_does_not_see_it(self):
		template = self.make()
		agent = self.stamped(template)
		self.assertIsNone(self.dto(agent, OTHER)["made_from"])

	def test_several_agents_of_one_template_read_it_once(self):
		template = self.make()
		first, second = self.stamped(template), self.stamped(template, version=1)
		rows = [frappe.db.get_value(DOCTYPE, a.name, "*", as_dict=True) for a in (first, second)]
		with _as(OWNER):
			found = card._made_from(rows, OWNER)
		self.assertEqual(
			found,
			{
				first.name: {"name": template.template_name, "version": 2},
				second.name: {"name": template.template_name, "version": 1},
			},
		)
		self.assertEqual(card._made_from([], OWNER), {})
