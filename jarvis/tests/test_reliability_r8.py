"""R8: every refusal on an agent thread came back as one reason, agent_unavailable."""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.agents import door
from jarvis.chat import api as chat_api
from jarvis.chat import user_agents_api
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as


class TestSendRefusalCodes(UserAgentCase):
	"""R8: each refusal on an agent thread has its own reason code."""

	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self.agent = self.make_agent(tools_json='["get_list"]', schedule_prompt="")
		keys = [door.budget_key(self.agent.name, u) for u in (OWNER, OTHER)]
		self.addCleanup(lambda: frappe.cache.delete(*keys))
		frappe.cache.delete(*keys)
		with _as(OWNER):
			self.conversation = user_agents_api.start_user_agent_chat(self.agent.name)["conversation"]

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def refusal(self, user=OWNER) -> dict:
		frappe.local.message_log = []
		with _as(user), patch("jarvis.chat.api.validate_can_send", return_value=(True, "")):
			out = chat_api.send_message(self.conversation, "hello")
		self.assertFalse(out["ok"])
		self.assertTrue(out["message"])
		return out

	def test_deleted(self):
		frappe.db.delete(DOCTYPE, {"name": self.agent.name})
		out = self.refusal()
		self.assertEqual(out["reason"], "agent_deleted")
		self.assertEqual(out["message"], "This agent was deleted. Start a new chat.")

	def test_unshared(self):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)
			doc.visibility = "Shared"
			doc.set("access", [{"principal_type": "User", "principal": OTHER}])
			doc.save()
		with _as(OTHER):
			self.conversation = user_agents_api.start_user_agent_chat(self.agent.name)["conversation"]
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)
			doc.visibility = "Private"
			doc.set("access", [])
			doc.save()
		out = self.refusal(OTHER)
		self.assertEqual(out["reason"], "agent_unshared")
		self.assertEqual(out["message"], "This agent was not found, or it is not shared with you.")

	def test_switched_off(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "enabled", 0)
		out = self.refusal()
		self.assertEqual(out["reason"], "agent_off")
		self.assertEqual(out["message"], "This agent is switched off. Turn it on to use it.")

	def test_site_switch_off(self):
		self.flag(False)
		self.assertEqual(self.refusal()["reason"], "agent_off")

	def test_not_ready(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "sync_status", "Pending")
		out = self.refusal()
		self.assertEqual(out["reason"], "agent_not_ready")
		self.assertIn("not ready yet", out["message"])

	def test_failed_sync_is_not_a_lock(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "sync_status", "Failed")
		self.assertEqual(self.refusal()["reason"], "busy")

	def test_budget_used(self):
		frappe.cache.set(door.budget_key(self.agent.name, OWNER), door.DEFAULT_MAX_RUNS)
		out = self.refusal()
		self.assertEqual(out["reason"], "budget_used")
		self.assertEqual(
			out["message"], "You have used your runs of this agent for today. Try again tomorrow."
		)

	def test_plan_gate_is_busy(self):
		with patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value="overloaded"):
			out = self.refusal()
		self.assertEqual(out["reason"], "busy")
		self.assertEqual(out["message"], door.RUN_SENTENCES["overloaded"])
