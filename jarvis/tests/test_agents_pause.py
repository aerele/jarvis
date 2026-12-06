"""BASE-7: "Pause all agents" for the site.

The switch is read at the one admission door (``door._gate``) for every kind of run and at
the agent tool limiter (``user_agents.tool_refusal``). A switch that cannot be read counts
as on (fail closed). Only a System Manager changes it, and every change leaves a comment.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import now_datetime

from jarvis.agents import api_controls, door, runner
from jarvis.chat import user_agent_scheduler, user_agents
from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import JarvisSettings
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_runner import RUN, SM_USER
from jarvis.tests.test_agents_runner import TestRoutineRunner as _Runner
from jarvis.tests.test_agents_self_routines import SelfRoutineCase
from jarvis.tests.test_part3_security import _ensure_user

SETTINGS = "Jarvis Settings"
PAUSE_ADMIN = "pause-admin@example.com"  # Jarvis Admin, not a System Manager


class TestAgentsPause(_Runner):
	"""Reuses the runner fixtures (an agent, a routine helper, commit and enqueue patched);
	the inherited runner tests are dropped below."""

	def pause(self, on: bool = True):
		frappe.db.set_single_value(SETTINGS, user_agents.PAUSE_FLAG, 1 if on else 0)

	def comments(self):
		return frappe.get_all(
			"Comment",
			filters={"reference_doctype": SETTINGS, "reference_name": SETTINGS, "comment_type": "Info"},
			fields=["content", "comment_email"],
			order_by="creation desc",
		)

	# the door

	def test_off_by_default_and_every_kind_passes(self):
		self.assertFalse(user_agents.is_paused())
		for kind in door.KINDS:
			with self.subTest(kind=kind):
				door.check(self.agent.name, OWNER, kind=kind)

	def test_every_kind_is_refused_while_paused_and_uses_no_run(self):
		self.pause()
		for kind in door.KINDS:
			with self.subTest(kind=kind):
				with self.assertRaises(user_agents.AgentsPausedError) as raised:
					door.admit(self.agent.name, OWNER, kind=kind)
				self.assertEqual(str(raised.exception), user_agents.PAUSED_SENTENCE)
				with self.assertRaises(user_agents.AgentsPausedError):
					door.check(self.agent.name, OWNER, kind=kind)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 0)
		self.pause(False)
		door.admit(self.agent.name, OWNER, kind="chat")

	def test_a_paused_refusal_keeps_the_chat_panel(self):
		# The SPA keeps the panel and shows the sentence for "busy" (no new contract code).
		self.assertEqual(door.refusal_code(user_agents.AgentsPausedError("x")), "busy")

	def test_an_unreadable_switch_fails_closed(self):
		real = frappe.db.get_single_value

		def broken(doctype, fieldname, *args, **kwargs):
			if fieldname == user_agents.PAUSE_FLAG:
				raise RuntimeError("database gone")
			return real(doctype, fieldname, *args, **kwargs)

		with patch.object(frappe.db, "get_single_value", side_effect=broken):
			self.assertTrue(user_agents.is_paused())
			for kind in ("routine", "channel", "chat", "try"):
				with self.subTest(kind=kind), self.assertRaises(user_agents.AgentsPausedError):
					door.admit(self.agent.name, OWNER, kind=kind)
		self.assertEqual(door.runs_today(self.agent.name, OWNER), 0)

	def test_a_site_before_migrate_counts_as_paused(self):
		meta = MagicMock()
		meta.has_field.return_value = False
		with patch("frappe.get_meta", return_value=meta):
			self.assertTrue(user_agents.is_paused())

	# each caller of the door

	def test_web_chat_send_is_refused(self):
		row = frappe.db.get_value(DOCTYPE, self.agent.name, "*", as_dict=True)
		with _as(OWNER):
			conv = user_agents.open_conversation(row)
		conv_doc = frappe.get_doc("Jarvis Conversation", conv)
		self.pause()
		with self.assertRaises(user_agents.AgentsPausedError):
			user_agents.refuse_send(conv_doc)
		with self.assertRaises(user_agents.AgentsPausedError):
			user_agents.refuse_send(conv_doc, count=True)

	def test_channel_message_gets_the_plain_sentence(self):
		from jarvis.agents import channels

		self.pause()
		self.assertIn("All agents are paused", channels._admit(self.agent.name, OWNER))

	def test_routine_start_and_retry_are_refused_and_create_no_run(self):
		routine = self.routine(self.list_step())
		self.pause()
		with self.assertRaises(user_agents.AgentsPausedError):
			runner.start(routine, trigger="manual", run_user=OWNER)
		self.assertFalse(frappe.db.exists(RUN, {"routine": routine}))
		self.pause(False)
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		frappe.db.set_value(RUN, run, "status", "failed")
		self.pause()
		with self.assertRaises(user_agents.AgentsPausedError):
			runner.retry(run, OWNER)

	def test_scheduled_run_is_skipped_quietly(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, {"schedule_enabled": 1, "schedule_prompt": "Report."})
		row = frappe.db.get_value(DOCTYPE, self.agent.name, "*", as_dict=True)
		before = frappe.db.count("Notification Log", {"for_user": OWNER})
		self.pause()
		# The sweep rolls back a refused admit; the test keeps its own transaction.
		self._start(patch.object(frappe.db, "rollback"))
		self.assertIsNone(user_agent_scheduler._admit_run(row, now_datetime()))
		after = frappe.db.get_value(
			DOCTYPE, self.agent.name, ["last_run_error", "last_run_message"], as_dict=True
		)
		self.assertEqual(after.last_run_error, "agents_paused")
		self.assertIn("all agents are paused", after.last_run_message)
		self.assertEqual(frappe.db.count("Notification Log", {"for_user": OWNER}), before)

	def test_tool_calls_stop_mid_turn(self):
		key = f"agent:{self.agent.agent_id}:dashboard:jarvis-chat-pause-1"
		self.assertNotEqual(
			user_agents.tool_refusal(key, OWNER, "get_list"), user_agents.PAUSED_TOOLS_SENTENCE
		)
		self.pause()
		self.assertEqual(user_agents.tool_refusal(key, OWNER, "get_list"), user_agents.PAUSED_TOOLS_SENTENCE)
		# Not an agent key: untouched by the pause.
		self.assertIsNone(user_agents.tool_refusal("agent:main:dashboard:jarvis-chat-a-1", OWNER, "get_list"))

	# the endpoints

	def test_only_a_system_manager_changes_the_switch(self):
		with _as(OWNER):
			self.assertFalse(api_controls.get_agents_pause()["data"]["can_change"])
			with self.assertRaises(frappe.PermissionError):
				api_controls.set_agents_pause(1)
		self.assertFalse(user_agents.is_paused())

	def test_pause_and_resume_keep_who_and_when_and_an_audit_comment(self):
		with _as(SM_USER):
			out = api_controls.set_agents_pause(1, reason="Bad routine on invoices")["data"]
		self.assertTrue(out["paused"] and out["changed"])
		self.assertEqual(out["paused_by"], SM_USER)
		self.assertTrue(out["paused_at"])
		self.assertTrue(out["can_change"])
		self.assertTrue(user_agents.is_paused())
		latest = self.comments()[0]
		self.assertIn("Paused all agents.", latest.content)
		self.assertIn("Bad routine on invoices", latest.content)
		self.assertEqual(latest.comment_email, SM_USER)
		# A shared reader sees the state and who to ask, and cannot change it.
		with _as(OTHER):
			seen = api_controls.get_agents_pause()["data"]
		self.assertEqual((seen["paused"], seen["paused_by"], seen["can_change"]), (True, SM_USER, False))
		# The same switch again writes nothing.
		count = len(self.comments())
		with _as(SM_USER):
			self.assertFalse(api_controls.set_agents_pause(1)["data"]["changed"])
		self.assertEqual(len(self.comments()), count)
		with _as(SM_USER):
			back = api_controls.set_agents_pause(0)["data"]
		self.assertEqual((back["paused"], back["paused_by"], back["paused_at"]), (False, None, None))
		self.assertIn("Turned all agents back on.", self.comments()[0].content)
		self.assertFalse(frappe.db.get_single_value(SETTINGS, "agents_paused_by"))

	# security review finding 6: the switch changes only through the endpoint

	def test_a_jarvis_admin_cannot_change_the_switch_by_saving_the_settings(self):
		_ensure_user(PAUSE_ADMIN, ["Jarvis User", "Jarvis Admin"])
		self.assertNotIn("System Manager", frappe.get_roles(PAUSE_ADMIN))
		with _as(SM_USER):
			api_controls.set_agents_pause(1)
		self.assertFalse(frappe.flags.get(JarvisSettings.PAUSE_API_FLAG))
		for field, value in (("agents_paused", 0), ("agents_paused_by", PAUSE_ADMIN)):
			with self.subTest(field), _as(PAUSE_ADMIN):
				doc = frappe.get_doc(SETTINGS)
				doc.set(field, value)
				with self.assertRaises(frappe.PermissionError):
					doc.save()
		with _as(PAUSE_ADMIN), self.assertRaises(frappe.PermissionError):
			frappe.client.set_value(SETTINGS, SETTINGS, "agents_paused", 0)
		self.assertTrue(user_agents.is_paused())
		# The endpoint still works, for a System Manager.
		with _as(SM_USER):
			self.assertTrue(api_controls.set_agents_pause(0)["data"]["changed"])
		self.assertFalse(user_agents.is_paused())

	def test_a_save_that_leaves_the_switch_alone_passes_the_guard(self):
		with _as(SM_USER):
			api_controls.set_agents_pause(1)
		doc = frappe.get_doc(SETTINGS)
		doc._doc_before_save = frappe.get_doc(SETTINGS)
		doc._guard_pause_fields()
		# As a form sends it: text, not a datetime or a number.
		doc.agents_paused_at = str(doc.agents_paused_at)
		doc.agents_paused = "1"
		doc._guard_pause_fields()
		doc.agents_paused = 0
		with self.assertRaises(frappe.PermissionError):
			doc._guard_pause_fields()

	def test_pause_stops_active_routine_runs(self):
		routine = self.routine(self.list_step())
		run = runner.start(routine, trigger="manual", run_user=OWNER)
		self.assertEqual(frappe.db.get_value(RUN, run, "status"), "queued")
		with _as(SM_USER):
			out = api_controls.set_agents_pause(1)["data"]
		self.assertGreaterEqual(out["runs_stopped"], 1)
		row = frappe.db.get_value(RUN, run, ["status", "error"], as_dict=True)
		self.assertEqual(row.status, "stopped")
		self.assertEqual(row.error, api_controls.PAUSED_RUN)
		# The queued job finds the run stopped and runs nothing.
		runner.execute(run)
		self.assertEqual(frappe.db.get_value(RUN, run, "status"), "stopped")

	def test_a_run_waiting_for_an_answer_keeps_waiting_and_cannot_be_approved(self):
		run, request = self.park()
		with _as(SM_USER):
			api_controls.set_agents_pause(1)
		self.assertEqual(frappe.db.get_value(RUN, run, "status"), "waiting_approval")
		with self.assertRaises(user_agents.AgentsPausedError):
			self.approve(request)
		self.assertEqual(frappe.db.get_value(RUN, run, "status"), "waiting_approval")
		self.assertEqual(frappe.db.get_value("Jarvis Approval Request", request, "status"), "Pending")
		self.pause(False)
		self.approve(request)
		self.assertEqual(frappe.db.get_value(RUN, run, "status"), "queued")


for _name in [n for n in dir(_Runner) if n.startswith("test_")]:
	setattr(TestAgentsPause, _name, None) if _name not in TestAgentsPause.__dict__ else None


class TestPausedCards(SelfRoutineCase):
	"""A card the agent parked before the pause waits; it runs once the agents are back on.
	The confirm path carries no agent session, so the door is ``pending_actions._execute``."""

	def test_an_agent_card_waits_while_paused_and_then_runs_with_its_agent_stamped(self):
		conv = self.thread()
		r, token, _card = self.call("save_routine", {"action": "on", "routine": self.mine}, conv=conv)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		frappe.db.set_single_value(SETTINGS, user_agents.PAUSE_FLAG, 1)
		refused = self.confirm(token)
		self.assertFalse(refused["ok"], refused)
		self.assertEqual(refused["reason_code"], "busy")
		self.assertIn("paused", refused["error"]["message"])
		self.assertEqual(self.enabled(), 0, "nothing ran")
		frappe.db.set_single_value(SETTINGS, user_agents.PAUSE_FLAG, 0)
		done = self.confirm(token)
		self.assertTrue(done["ok"], done)
		self.assertEqual(self.enabled(), 1)
		# BASE-8: the confirm's audit row names the agent.
		self.assertTrue(
			frappe.db.exists("Jarvis Agent Write", {"tool": "save_routine", "agent": self.agent.name})
		)
