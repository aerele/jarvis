"""The root agent's guided builder: propose_agent, save_agent, propose_routine, save_routine.

The propose tools never write. The save tools are always gated (a confirm card), write as
the session user through the Agents page code, and are refused in a user agent's session
or a routine run. Starter templates are checked against the real step registry."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import frappe

from jarvis import api
from jarvis.agents import (
	api_agents,
	api_routine_editor,
	api_routines,
	builder,
	door,
	routine_store,
	runner,
	schedule_text,
	step_registry,
	templates,
)
from jarvis.chat import approvals_api, plugin_routes, user_agents
from jarvis.chat.actions_api import confirm_tool
from jarvis.exceptions import PermissionDeniedError
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as
from jarvis.tests.test_confirm_gate import _spy_mint
from jarvis.tests.test_part3_security import _ensure_user
from jarvis.tools import _agent_run_ctx
from jarvis.tools.registry import dispatch

ROUTINE = "Jarvis Routine"
SALES_USER = "ab-sales@example.com"
BUILDER_TOOLS = user_agents.BUILDER_TOOLS
MAIL_TOOLS = '["get_list", "send_email"]'
SALES_ARGS = {"title": "Quotation follow-up", "template": "sales_quotation_followup"}


class BuilderCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		_ensure_user(SALES_USER, ["Jarvis User", "Sales User"])
		frappe.db.delete(ROUTINE)
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(_agent_run_ctx.clear_session_key)
		self.addCleanup(lambda: setattr(frappe.flags, "in_agent_routine", False))

	def tool(self, name, user=OWNER, **args):
		with _as(user):
			return dispatch(name, args)

	def agents(self):
		return frappe.db.count(DOCTYPE)

	def routines(self):
		return frappe.db.count(ROUTINE)


class TestProposeAgent(BuilderCase):
	def test_offers_templates_for_a_sales_user(self):
		out = self.tool("propose_agent", user=SALES_USER)
		by_key = {t["key"]: t for t in out["routine_templates"]}
		self.assertEqual(
			set(by_key),
			{"sales_quotation_followup", "overdue_invoice_reminder", "low_stock_alert", "daily_summary"},
		)
		self.assertTrue(by_key["sales_quotation_followup"]["suggested"])
		self.assertFalse(by_key["overdue_invoice_reminder"]["suggested"])
		self.assertEqual(out["routine_templates"][0]["key"], "sales_quotation_followup")
		self.assertIn("Sales User", out["roles"])
		self.assertEqual(out["limits"], {"owned": 0, "max_per_owner": 5})
		self.assertEqual([q["key"] for q in out["questions"]][:3], ["job", "who", "never"])
		self.assertIn("get_list", [t for ids in out["tool_choices"].values() for t in ids])
		self.assertIn("one job", out["guide"].lower())
		self.assertNotIn("name: agent-builder", out["guide"])

	def test_a_new_agent_request_hands_off_to_the_setup_dialog(self):
		out = self.tool("propose_agent", role_hint="I chase overdue invoices")
		self.assertEqual(
			out["setup"],
			{"card": "agent_setup", "job": "I chase overdue invoices", "owned": 0, "max": 5, "at_cap": False},
		)
		self.assertIn("Do not ask the questions yourself", out["note"])
		self.assertTrue(out["guide"].startswith("A card with a button"))

	def test_the_interview_asks_the_must_haves_on_one_card(self):
		"""BLD-2 (M-130): the must-have facts with card types, at most 5 asked, the person's
		connected apps as choices, and a guide that says read first, then one jarvis-ask card."""
		apps = [{"connector": "c1", "key": "gmail", "label": "Gmail"}]
		with patch("jarvis.agents.agent_apps.connected_apps", return_value=apps):
			out = self.tool("propose_agent")
		by_key = {q["key"]: q for q in out["questions"]}
		self.assertEqual(list(by_key), ["job", "who", "never", "when", "ask_first", "apps"])
		self.assertEqual(by_key["ask_first"]["type"], "yesno")
		self.assertEqual(by_key["apps"]["choices"], ["Gmail", "None, only the ERP"])
		self.assertEqual(out["connected_apps"], ["Gmail"])
		self.assertEqual(out["ask"]["max_questions"], 5)
		for words in ("jarvis-ask", "(my pick)", "Read before I ask", "assumptions"):
			with self.subTest(words=words):
				self.assertIn(words, out["guide"])
		# The step table lives in the routine guide, not in the builder guide.
		self.assertNotIn("| `erp.create_draft` |", out["guide"])
		self.assertIn("check.rule", builder.routine_guide()["steps"])

	def test_the_trimmed_guide_keeps_the_rules_the_model_still_needs(self):
		"""S0 (guide trim): the cuts were rules a refusal or the routine guide also teaches.
		The rules below stay in the guide itself, and the cut wording does not come back."""
		guide = builder.guide_text()
		for words in (
			"The `save` tools always ask on a card first",
			"Routines are saved OFF.",
			"`ask_first=true`",
			"I first call `jarvis__propose_routine(agent=...)`",
			"`names_and_numbers_from_input`",
			"`required_fields`",
			"`tools=[...]`",
			"ask first before changes or not",
			"I never try to get around a refusal",
		):
			with self.subTest(words=words):
				self.assertIn(words, guide)
		for gone in ("inside an agent's own session", "from the Agents page", "legacy Custom"):
			with self.subTest(gone=gone):
				self.assertNotIn(gone, guide)

	def test_the_interview_answers_when_the_apps_cannot_be_read(self):
		with patch("jarvis.agents.agent_apps.connected_apps", side_effect=RuntimeError("down")):
			out = self.tool("propose_agent")
		self.assertEqual(out["connected_apps"], [])
		self.assertEqual(
			[q for q in out["questions"] if q["key"] == "apps"][0]["choices"], ["None, only the ERP"]
		)

	def test_a_draft_is_checked_and_never_written(self):
		out = self.tool(
			"propose_agent",
			agent_name="Quote helper",
			instructions="You follow up on open quotations. Never promise a price.",
			tools=["get_list", "send_email"],
		)
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["problems"], [])
		self.assertIn("Agent: Quote helper", out["preview"])
		# a Custom agent also has the two routine tools (the routines switch is on, Amendments 21)
		self.assertIn("Tools (4): get_list, send_email, propose_routine, save_routine", out["preview"])
		self.assertEqual(self.agents(), 0)
		self.sync.assert_not_called()

	def test_a_bad_draft_comes_back_as_problems(self):
		out = self.tool("propose_agent", agent_name="Builder", tools=["save_agent"])
		self.assertFalse(out["valid"])
		self.assertIn("save_agent", out["problems"][0])
		self.assertEqual(self.agents(), 0)

	def test_a_draft_for_an_update_never_changes_the_stored_agent(self):
		agent = self.make_agent()
		out = self.tool("propose_agent", agent=agent.name, instructions="New brief.", tools=["get_list"])
		self.assertTrue(out["valid"], out)
		stored = frappe.db.get_value(DOCTYPE, agent.name, ["instructions", "tools_json"], as_dict=True)
		self.assertNotEqual(stored.instructions, "New brief.")

	def test_an_update_draft_keeps_rows_the_agent_already_has(self):
		"""A person who was disabled after the share does not make an unrelated edit fail."""
		agent = self.make_agent(
			visibility="Shared", access=[{"principal_type": "User", "principal": OTHER}], enabled=1
		)
		frappe.db.set_value("User", OTHER, "enabled", 0)
		self.addCleanup(frappe.db.set_value, "User", OTHER, "enabled", 1)
		out = self.tool("propose_agent", agent=agent.name, instructions="A new short brief.")
		self.assertTrue(out["valid"], out)

	def test_the_agent_builder_tools_cannot_be_picked(self):
		# Amendments 13: the routine tools may be picked (an agent's own thread adds
		# routines to itself); the tools that build or change agents never.
		agent_tools = set(user_agents.AGENT_BUILDER_TOOLS)
		self.assertFalse(agent_tools & set(user_agents.pickable_tools()))
		for group in user_agents.pickable_groups():
			self.assertFalse({t["id"] for t in group["tools"]} & agent_tools)


class TestSaveAgent(BuilderCase):
	ARGS = {
		"agent_name": "Quote helper",
		"instructions": "You follow up on open quotations. Never promise a price.",
		"tools": ["get_list", "send_email"],
	}

	def test_the_call_parks_a_confirm_card_and_writes_nothing(self):
		patcher, captured = _spy_mint()
		with _as(OWNER), patch("jarvis.api.dispatch") as disp, patcher:
			r = api._run_tool("save_agent", dict(self.ARGS))
		self.assertFalse(disp.called, "the agent was saved before the person confirmed")
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		self.assertTrue(captured.get("token"))
		self.assertEqual(self.agents(), 0)
		self.assertIn("save_agent", api._BRAKE)
		self.assertNotIn("save_agent", api._COVERED)
		self.assertIn("Create agent Quote helper with 2 tools", api._describe_call("save_agent", self.ARGS))

	def test_the_whole_path_park_then_confirm_with_the_switch_off(self):
		"""The real entry: arguments parsed, a card parked, nothing written, then the
		person's confirm writes the agent. ``enabled=False`` is a real value."""
		args = {**self.ARGS, "enabled": False, "model_ref": "", "skills": []}
		patcher, captured = _spy_mint()
		with _as(OWNER), patcher:
			parked = api._run_tool("save_agent", args)
			self.assertEqual(parked["data"]["status"], "pending_confirmation")
			self.assertEqual(self.agents(), 0)
			done = confirm_tool(captured["token"])
		self.assertTrue(done["ok"], done)
		row = frappe.db.get_value(DOCTYPE, {"agent_name": "Quote helper"}, "*", as_dict=True)
		self.assertEqual((row.owner, row.enabled), (OWNER, 0))
		self.assertEqual(json.loads(row.tools_json), ["get_list", "send_email"])

	def test_no_card_for_a_save_that_can_only_fail(self):
		for i in range(5):
			self.make_agent(agent_name=f"Agent {i}")
		patcher, captured = _spy_mint()
		with _as(OWNER), patcher:
			r = api._run_tool("save_agent", dict(self.ARGS))
			self.assertFalse(r["ok"])
			self.assertIn("at most 5 agents", r["error"]["message"])
			self.flag(False)
			off = api._run_tool("save_agent", dict(self.ARGS))
		self.assertFalse(off["ok"])
		self.assertIsNone(captured.get("token"), "a card was parked for a save that cannot run")

	def test_confirming_the_card_creates_the_callers_agent(self):
		with _as(OWNER):
			r = api.dispatch_confirmed("save_agent", dict(self.ARGS), allow_risky=True)
		self.assertTrue(r["ok"], r)
		row = frappe.db.get_value(DOCTYPE, r["data"]["name"], "*", as_dict=True)
		self.assertEqual(row.owner, OWNER)
		self.assertEqual(row.agent_name, "Quote helper")
		self.assertEqual(row.visibility, "Private")
		self.assertEqual(json.loads(row.tools_json), ["get_list", "send_email"])
		self.assertEqual(row.enabled, 1)

	def test_the_save_is_refused_when_the_call_was_not_carded(self):
		from jarvis.tools import _write_risk

		with _as(OWNER), _write_risk.guard_scope(brake=True):
			with self.assertRaises(PermissionDeniedError):
				dispatch("save_agent", dict(self.ARGS))
		self.assertEqual(self.agents(), 0)

	def test_five_agents_per_owner(self):
		for i in range(5):
			self.make_agent(agent_name=f"Agent {i}")
		with self.assertRaisesRegex(frappe.ValidationError, "at most 5 agents"):
			self.tool("save_agent", **self.ARGS)
		self.assertEqual(self.agents(), 5)

	def test_another_persons_agent_cannot_be_changed(self):
		agent = self.make_agent()
		with self.assertRaises(PermissionDeniedError):
			self.tool("save_agent", user=OTHER, agent=agent.name, instructions="Hijacked.")
		self.assertNotEqual(frappe.db.get_value(DOCTYPE, agent.name, "instructions"), "Hijacked.")

	def test_the_owner_updates_their_agent(self):
		agent = self.make_agent()
		out = self.tool("save_agent", agent=agent.name, instructions="Short brief.", tools=["get_list"])
		self.assertEqual((out["name"], out["created"]), (agent.name, False))
		stored = frappe.db.get_value(DOCTYPE, agent.name, ["instructions", "tools_json"], as_dict=True)
		self.assertEqual(stored.instructions, "Short brief.")
		self.assertEqual(json.loads(stored.tools_json), ["get_list"])

	def test_a_builder_tool_cannot_be_given_to_an_agent(self):
		with self.assertRaisesRegex(frappe.ValidationError, "save_agent"):
			self.tool("save_agent", agent_name="Loop", tools=["save_agent"])
		self.assertEqual(self.agents(), 0)

	def test_the_feature_flag_applies(self):
		self.flag(False)
		with self.assertRaises(frappe.PermissionError):
			self.tool("save_agent", **self.ARGS)


# The one table of the schedule words (the frontend lib has the same table in
# agentRoutineWhen.spec.js): (cron, the plain words, True when it is the custom fallback).
SCHEDULE_WORDS = (
	("0 9 * * *", "Every day at 9:00 AM", False),
	("30 17 * * *", "Every day at 5:30 PM", False),
	("0 0 * * *", "Every day at 12:00 AM", False),
	("0 12 * * *", "Every day at 12:00 PM", False),
	("0 9 * * 1-5", "Every weekday at 9:00 AM", False),
	("0 9 * * 1", "Every Monday at 9:00 AM", False),
	("0 18 * * 5", "Every Friday at 6:00 PM", False),
	("0 8 * * 0", "Every Sunday at 8:00 AM", False),
	("0 8 * * 7", "Every Sunday at 8:00 AM", False),
	("0 * * * *", "Every hour", False),
	("*/15 * * * *", "Every 15 minutes", False),
	("*/5 * * * *", "Every 5 minutes", False),
	("* * * * *", "Every minute", False),
	("0 */2 * * *", "Every 2 hours", False),
	("0 9 1 * *", "On the 1st of every month at 9:00 AM", False),
	("0 9 2 * *", "On the 2nd of every month at 9:00 AM", False),
	("0 9 3 * *", "On the 3rd of every month at 9:00 AM", False),
	("0 9 11 * *", "On the 11th of every month at 9:00 AM", False),
	("0 9 22 * *", "On the 22nd of every month at 9:00 AM", False),
	("0 9 * 1 *", "On a custom schedule", True),
	("0 9,17 * * *", "On a custom schedule", True),
	("0 9 * * 1,3", "Every Monday and Wednesday at 9:00 AM", False),
	("0 18 * * 1,4", "Every Monday and Thursday at 6:00 PM", False),
	("0 7 * * 1,3,5", "Every Monday, Wednesday and Friday at 7:00 AM", False),
	("0 9 * * 1,1", "On a custom schedule", True),
	("0 9 * * 1,8", "On a custom schedule", True),
	("5-10 * * * *", "On a custom schedule", True),
	("0 25 * * *", "On a custom schedule", True),
	("61 9 * * *", "On a custom schedule", True),
	("0 9 32 * *", "On a custom schedule", True),
	("not a schedule", "On a custom schedule", True),
	("", "On a custom schedule", True),
)


class TestGuideTeachesAgentTask(unittest.TestCase):
	def test_the_step_guide_gives_agent_task_for_a_job_not_only_ask(self):
		# Catches: the builder refusing "give a teammate a task" because the guide left agent.task unclear.
		text = builder.GUIDE_NEW_STEPS
		self.assertIn("agent.task", text)
		self.assertIn("HANDS ONE JOB", text)
		self.assertIn("give Dunning the task", text)
		self.assertIn("agent.ask", text)


class TestScheduleWords(unittest.TestCase):
	def test_the_table_of_cron_strings(self):
		for cron, words, custom in SCHEDULE_WORDS:
			with self.subTest(cron=cron):
				self.assertEqual(schedule_text.words(cron), (words, custom))

	def test_no_plain_words_hold_a_cron_string_or_a_dash(self):
		for cron, _words, custom in SCHEDULE_WORDS:
			text = schedule_text.words(cron)[0]
			self.assertNotRegex(text, r"[*/]|\d+ \d+ ", cron)
			self.assertNotRegex(text, "[\u2013\u2014]")

	def test_a_24_hour_site_reads_24_hour(self):
		self.assertEqual(schedule_text.words("0 17 * * *", hour12=False)[0], "Every day at 17:00")
		self.assertEqual(schedule_text.words("5 9 * * 1-5", hour12=False)[0], "Every weekday at 09:05")
		self.assertEqual(schedule_text.words("*/15 * * * *", hour12=False)[0], "Every 15 minutes")

	def test_the_site_format_is_12_hour_unless_it_is_the_short_24_hour_one(self):
		for fmt, hour12 in (
			("HH:mm:ss", True),
			(None, True),
			("", True),
			("hh:mm a", True),
			("HH:mm", False),
		):
			with self.subTest(fmt=fmt), patch.object(schedule_text, "_site_time_format", return_value=fmt):
				self.assertIs(schedule_text.hour12_for_site(), hour12)

	def test_the_time_zone_shows_only_when_it_differs_from_the_persons_own(self):
		own = "Asia/Kolkata"
		same = ("Asia/Kolkata", "Asia/Calcutta", None, "")
		for tz in same:
			with self.subTest(tz=tz):
				self.assertEqual(
					schedule_text.words("0 9 * * *", tz=tz, own_tz=own)[0], "Every day at 9:00 AM"
				)
		self.assertEqual(
			schedule_text.words("0 9 * * *", tz="America/New_York", own_tz=own)[0],
			"Every day at 9:00 AM (America/New_York)",
		)
		self.assertEqual(schedule_text.words("0 * * * *", tz="America/New_York", own_tz=own)[0], "Every hour")
		self.assertEqual(
			schedule_text.words("0 9 * * 1-3", tz="America/New_York", own_tz=own)[0],
			"On a custom schedule",
		)


class TestRoutineTools(BuilderCase):
	def setUp(self):
		super().setUp()
		self.agent = self.make_agent(tools_json=MAIL_TOOLS, enabled=1)

	def test_propose_never_writes_and_reads_in_plain_words(self):
		out = self.tool("propose_routine", agent=self.agent.name, **SALES_ARGS)
		self.assertTrue(out["valid"], out)
		self.assertEqual(self.routines(), 0)
		self.assertEqual(len(out["plain_steps"]), 3)
		self.assertTrue(out["plain_steps"][0].startswith("1. Find open quotations: Find Quotation records"))
		self.assertIn("Send an email to the contact_email of each record of step 1", out["plain_steps"][2])
		self.assertEqual(out["changes"], "Changes: asks you first")
		self.assertEqual(out["when"], "Every weekday at 9:00 AM")

	def test_propose_refuses_an_unregistered_step(self):
		out = self.tool(
			"propose_routine", agent=self.agent.name, title="X", steps=[{"step": "erp.nuke", "params": {}}]
		)
		self.assertFalse(out["valid"])
		self.assertIn("unknown step type", out["problems"][0])

	def test_the_agent_must_be_on_for_a_routine(self):
		off = self.make_agent(tools_json=MAIL_TOOLS, enabled=0, agent_name="Off agent")
		out = self.tool("propose_routine", agent=off.name, **SALES_ARGS)
		self.assertFalse(out["valid"])
		self.assertIn("Switch this agent on first", out["problems"][0])

	def test_save_creates_the_routine_off_and_owned_by_the_caller(self):
		with patch("jarvis.agents.routine_store.save_routine", wraps=routine_store.save_routine) as store:
			out = self.tool("save_routine", agent=self.agent.name, **SALES_ARGS)
		store.assert_called_once()
		self.assertEqual(store.call_args.kwargs, {"owner": OWNER})
		row = frappe.db.get_value(ROUTINE, out["routine"], "*", as_dict=True)
		self.assertEqual((row.enabled, row.routine_owner, row.owner), (0, OWNER, OWNER))
		self.assertEqual(
			(row.agent, row.version, row.trigger_type, row.cron),
			(self.agent.name, 1, "schedule", "0 9 * * 1-5"),
		)
		self.assertIsNone(row.next_run_at, "a routine that is off has no next run")
		steps = frappe.get_all(
			"Jarvis Routine Step", filters={"parent": row.name}, fields=["step"], order_by="idx asc"
		)
		self.assertEqual([s.step for s in steps], ["erp.list", "think.json", "erp.send_email"])
		self.assertEqual(row.ask_first, 1, "the template asks before it sends")
		self.assertEqual((out["doctype"], out["enabled"]), (ROUTINE, 0))

	def test_the_save_call_parks_a_proposal_and_saves_nothing(self):
		patcher, captured = _spy_mint()
		args = {"agent": self.agent.name, **SALES_ARGS}
		with _as(OWNER):
			conv = frappe.get_doc({"doctype": "Jarvis Conversation", "title": "af main chat"})
			conv = conv.insert(ignore_permissions=True).name
		self.addCleanup(drop_chat, conv)
		with _as(OWNER), patch("jarvis.api.dispatch") as disp, patcher:
			r = api._run_tool("save_routine", args, conversation=conv)
			no_chat = api._run_tool("save_routine", args)
		self.assertFalse(disp.called)
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		self.assertIn("Review steps", r["data"]["note"])
		# The page reads the parked row, so a call with no saved chat has nothing to open.
		self.assertEqual(no_chat["error"]["code"], "ConfirmationUnavailableError")
		self.assertEqual(self.routines(), 0)
		self.assertIn("save_routine", api._BRAKE)
		self.assertIn(
			"Proposed routine Quotation follow-up from the sales_quotation_followup template, not saved yet",
			api._describe_call("save_routine", args),
		)

	def test_a_routine_is_saved_through_the_confirmed_path_too(self):
		with _as(OWNER):
			r = api.dispatch_confirmed(
				"save_routine", {"agent": self.agent.name, **SALES_ARGS}, allow_risky=True
			)
		self.assertTrue(r["ok"], r)
		self.assertEqual(frappe.db.get_value(ROUTINE, r["data"]["name"], "enabled"), 0)

	def test_save_refuses_an_unknown_step(self):
		with self.assertRaisesRegex(frappe.ValidationError, "unknown step type"):
			self.tool(
				"save_routine", agent=self.agent.name, title="X", steps=[{"step": "erp.nuke", "params": {}}]
			)
		self.assertEqual(self.routines(), 0)

	def test_save_refuses_a_tool_not_on_the_agents_list(self):
		reader = self.make_agent(tools_json='["get_list"]', enabled=1, agent_name="Reader")
		with self.assertRaisesRegex(frappe.ValidationError, "send_email"):
			self.tool("save_routine", agent=reader.name, **SALES_ARGS)
		self.assertEqual(self.routines(), 0)

	def test_save_refuses_an_email_with_no_address_and_says_what_to_ask(self):
		steps = [
			{"step": "erp.list", "out": "q", "params": {"doctype": "Quotation", "fields": ["name"]}},
			{
				"step": "erp.send_email",
				"params": {
					"input_from": "q",
					"subject_from": "name",
					"body_from": "name",
					"doctype": "Quotation",
					"name_from": "name",
				},
			},
		]
		with self.assertRaisesRegex(frappe.ValidationError, "which email address should it send to"):
			self.tool("save_routine", agent=self.agent.name, title="No address", steps=steps)
		out = self.tool("propose_routine", agent=self.agent.name, title="No address", steps=steps)
		self.assertFalse(out["valid"])
		self.assertEqual(out["ask"][0]["missing"], "to")

	def test_save_refuses_a_condition_on_a_field_the_user_cannot_read(self):
		frappe.make_property_setter(
			{
				"doctype": "Note",
				"fieldname": "content",
				"property": "permlevel",
				"value": 5,
				"property_type": "Int",
			}
		)
		frappe.clear_cache(doctype="Note")

		def undo():
			frappe.db.delete(
				"Property Setter", {"doc_type": "Note", "field_name": "content", "property": "permlevel"}
			)
			frappe.clear_cache(doctype="Note")

		self.addCleanup(undo)
		trigger = {"type": "document_event", "event_doctype": "Note", "event": "after_insert"}
		steps = [{"step": "erp.list", "params": {"doctype": "Note", "fields": ["name"]}}]
		kwargs = {"agent": self.agent.name, "steps": steps}
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be used.*content"):
			self.tool(
				"save_routine",
				title="Peek",
				trigger={**trigger, "event_condition": {"content": "secret"}},
				**kwargs,
			)
		self.assertEqual(self.routines(), 0)
		# Control: a field the person can read passes the same check.
		out = self.tool(
			"save_routine", title="Fine", trigger={**trigger, "event_condition": {"title": "Open"}}, **kwargs
		)
		self.assertEqual(frappe.db.get_value(ROUTINE, out["routine"], "enabled"), 0)

	def test_another_person_cannot_save_a_routine_on_a_private_agent(self):
		with self.assertRaises(frappe.PermissionError):
			self.tool("save_routine", user=OTHER, agent=self.agent.name, **SALES_ARGS)
		self.assertEqual(self.routines(), 0)

	def test_the_same_title_is_not_saved_twice(self):
		self.tool("save_routine", agent=self.agent.name, **SALES_ARGS)
		with self.assertRaisesRegex(frappe.ValidationError, "already have a routine with this title"):
			self.tool("save_routine", agent=self.agent.name, **SALES_ARGS)
		self.assertEqual(self.routines(), 1)

	def test_template_answers_fill_the_steps(self):
		stocker = self.make_agent(tools_json='["get_list"]', enabled=1, agent_name="Stocker")
		out = self.tool(
			"propose_routine",
			agent=stocker.name,
			template="low_stock_alert",
			answers={"threshold": 12},
		)
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["steps"][0]["params"]["filters"], {"actual_qty": ["<", 12]})
		self.assertEqual(out["steps"][1]["params"]["template"], "{count} items are low on stock.")

	def test_a_document_event_needs_its_document_type(self):
		out = self.tool(
			"propose_routine",
			agent=self.agent.name,
			title="Event",
			steps=[{"step": "erp.list", "params": {"doctype": "Note", "fields": ["name"]}}],
			trigger={"type": "document_event", "event": "after_insert"},
		)
		self.assertFalse(out["valid"])
		self.assertIn("document type", out["problems"][0])

	def test_no_card_for_a_routine_that_can_only_fail(self):
		patcher, captured = _spy_mint()
		with _as(OWNER), patcher:
			r = api._run_tool(
				"save_routine", {"agent": self.agent.name, "title": "X", "steps": [{"step": "erp.nuke"}]}
			)
		self.assertFalse(r["ok"])
		self.assertIsNone(captured.get("token"))

	def test_an_unknown_template_is_refused(self):
		out = self.tool("propose_routine", agent=self.agent.name, template="nope")
		self.assertFalse(out["valid"])
		self.assertIn("nope", out["problems"][0])


class TestStarterTemplates(BuilderCase):
	def test_each_template_passes_the_step_checks_for_an_agent_with_its_tools(self):
		found = templates.list_templates()
		self.assertEqual(len(found), 4)
		for template in found:
			with self.subTest(template=template["key"]):
				agent = self.make_agent(
					tools_json=json.dumps(template["tools"]), enabled=1, agent_name=template["key"][:40]
				)
				plan = templates.render(template)
				rows = [
					{
						"step_no": n,
						"step": s["step"],
						"params_json": json.dumps(s["params"]),
						"out": s.get("out"),
					}
					for n, s in enumerate(plan["steps"], start=1)
				]
				step_registry.check_steps(rows, agent=agent.name)
				self.assertTrue(all(step_registry.spec(s["step"]) for s in plan["steps"]))
				self.assertNotIn("@", json.dumps(plan["steps"]))

	def test_a_template_needs_the_tools_it_names(self):
		agent = self.make_agent(tools_json='["get_doc"]', enabled=1)
		plan = templates.render(templates.get_template("overdue_invoice_reminder"))
		rows = [
			{"step_no": n, "step": s["step"], "params_json": json.dumps(s["params"]), "out": s.get("out")}
			for n, s in enumerate(plan["steps"], start=1)
		]
		with self.assertRaisesRegex(frappe.ValidationError, "get_list"):
			step_registry.check_steps(rows, agent=agent.name)

	def test_a_wrong_answer_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "must be a whole number"):
			templates.render(templates.get_template("low_stock_alert"), {"threshold": "many"})


class TestAgentCannotBuild(BuilderCase):
	CALLS = {
		"propose_agent": {"agent_name": "Child"},
		"save_agent": {"agent_name": "Child", "tools": ["get_list"]},
		"propose_routine": {"template": "sales_quotation_followup"},
		"save_routine": {"template": "sales_quotation_followup"},
	}

	def setUp(self):
		super().setUp()
		self.agent = self.make_agent(tools_json=MAIL_TOOLS, enabled=1)

	def test_agent_tools_and_the_save_body_are_refused_in_a_user_agent_session(self):
		# Amendments 13: the agent's own web thread may only CHECK a routine on itself
		# (and park a save_routine card, test_agents_abilities); the agent tools and the
		# save body (which runs only from the person's confirm) stay refused.
		_agent_run_ctx.set_session_key(f"agent:{self.agent.agent_id}:dashboard:jarvis-chat-x-1")
		for name, args in self.CALLS.items():
			if name == "propose_routine":
				continue
			with self.subTest(tool=name):
				if name.endswith("routine"):
					args = {**args, "agent": self.agent.name}
				with self.assertRaisesRegex(PermissionDeniedError, "cannot build or change agents"):
					self.tool(name, **args)
		self.assertEqual(self.agents(), 1)
		self.assertEqual(self.routines(), 0)

	def test_the_four_tools_are_refused_in_a_telegram_session(self):
		_agent_run_ctx.set_session_key(f"agent:{self.agent.agent_id}:telegram:direct:42")
		for name, args in self.CALLS.items():
			with self.subTest(tool=name), self.assertRaises(PermissionDeniedError):
				self.tool(name, **({**args, "agent": self.agent.name} if name.endswith("routine") else args))

	def test_the_four_tools_are_refused_in_a_routine_run(self):
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = self.agent.name
		for name, args in self.CALLS.items():
			with self.subTest(tool=name), self.assertRaises(PermissionDeniedError):
				self.tool(name, **({**args, "agent": self.agent.name} if name.endswith("routine") else args))

	def test_the_call_limiter_never_lets_an_agent_call_them(self):
		"""The tool limiter answers a refusal for every builder tool, even when the owner
		put the name in the agent's tool list by hand."""
		frappe.db.set_value(DOCTYPE, self.agent.name, "tools_json", json.dumps(list(BUILDER_TOOLS)))
		key = f"agent:{self.agent.agent_id}:dashboard:jarvis-chat-x-1"
		for name in user_agents.AGENT_BUILDER_TOOLS:
			with self.subTest(tool=name):
				self.assertIsNotNone(user_agents.tool_refusal(key, OWNER, name))


TEMPLATE_USERS = {
	"low_stock_alert": ("af-tpl-stock@example.com", ["Jarvis User", "Stock User", "Stock Manager"]),
	"overdue_invoice_reminder": (
		"af-tpl-acc@example.com",
		["Jarvis User", "Accounts User", "Accounts Manager"],
	),
	"sales_quotation_followup": ("af-tpl-sales@example.com", ["Jarvis User", "Sales User", "Sales Manager"]),
}
ROUTE = "jarvis.triggers.llm_task_client._call_route"
FAR_PAST = "2000-01-01"


class TestTemplatesRunEndToEnd(BuilderCase):
	"""Each starter template is saved through ``save_routine`` for an agent that has its
	tools, run with the model mocked at ``_call_route`` up to the owner's answer ("Ask me
	first"), approved by the owner, and must write once with exactly the approved values."""

	def setUp(self):
		super().setUp()
		for user, roles in TEMPLATE_USERS.values():
			_ensure_user(user, roles)
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self._start(patch("jarvis.agents.runner._commit"))
		self._start(patch("jarvis.agents.runner._enqueue"))
		self._start(patch("jarvis.agents.runner._sleep"))
		self.marker = f"aftpl{frappe.generate_hash(length=6)}"
		self.drop_leftovers()
		self.outgoing_account()

	@staticmethod
	def drop_leftovers():
		"""Earlier runs leave committed ``aftpl`` records with the same far-past date; they would
		fill the template's limited list and push this run's records out. System context."""
		for doctype in ("Sales Invoice", "Quotation"):
			frappe.db.delete(doctype, {"name": ("like", "aftpl%")})

	def outgoing_account(self):
		"""A default outgoing account so the send queues; nothing here flushes the queue."""
		frappe.db.set_value("Email Account", {"default_outgoing": 1}, "default_outgoing", 0)
		smtp = "frappe.email.doctype.email_account.email_account.EmailAccount.validate_smtp_conn"
		with patch(smtp):
			self._insert_outgoing_account()
		frappe.clear_cache()

	def _insert_outgoing_account(self):
		frappe.get_doc(
			{
				"doctype": "Email Account",
				"email_account_name": f"AF template test {self.marker}",
				"email_id": f"{self.marker}-out@example.com",
				"enable_outgoing": 1,
				"default_outgoing": 1,
				"smtp_server": "localhost",
				"smtp_port": 25,
				"password": "not-used",
				"always_use_account_email_id_as_sender": 1,
			}
		).insert(ignore_permissions=True)

	def agent_and_routine(self, key):
		user, _roles = TEMPLATE_USERS[key]
		template = templates.get_template(key)
		agent = self.make_agent(
			user, tools_json=json.dumps(template["tools"]), enabled=1, agent_name=key[:40], schedule_prompt=""
		)
		keys = [door.budget_key(agent.name, user)]
		self.addCleanup(lambda: frappe.cache.delete(*keys))
		frappe.cache.delete(*keys)
		saved = self.tool("save_routine", user=user, agent=agent.name, template=key)
		return user, saved["routine"]

	def model_for_each(self, prompt_writes):
		"""A ``_call_route`` that answers each unit from its own input, like a model that copies
		the record and writes the mail. ``prompt_writes(item) -> (subject, body)``."""

		def fake(path, body, timeout):
			if path == plugin_routes.LLM_TASK_MODELS_PATH:
				models = [{"provider": "anthropic", "model": "claude-opus-5"}]
				return 200, json.dumps({"ok": True, "models": models}).encode()
			args = body["args"]
			item = json.loads(args["input"])
			subject, text = prompt_writes(item)
			wanted = args["schema"]["properties"]
			answer = {key: item[key] for key in wanted if key in item} | {"subject": subject, "body": text}
			details = {"json": answer, "provider": "anthropic", "model": "claude-opus-5"}
			return 200, json.dumps({"ok": True, "result": {"content": [], "details": details}}).encode()

		return fake

	def run_to_gate(self, user, routine, model=None):
		run = runner.start(routine, trigger="manual", run_user=user)
		with patch(ROUTE, side_effect=model) if model else patch(ROUTE):
			runner.execute(run)
		row = frappe.db.get_value("Jarvis Routine Run", run, "*", as_dict=True)
		failed = frappe.get_all(
			"Jarvis Routine Run Step",
			filters={"run": run, "status": "error"},
			fields=["step", "error_code", "error_message", "error_log"],
		)  # nosemgrep: system context in a test
		self.assertEqual(row.status, "waiting_approval", failed)
		return run, row

	def approve(self, user, run, row):
		with _as(user):
			approvals_api.decide(row.approval_request, "Approve", 1)
		with patch(ROUTE):
			runner.resume(run, user)
		return frappe.db.get_value("Jarvis Routine Run", run, "*", as_dict=True)

	def mails_about(self, doctype, name):
		return frappe.get_all(
			"Communication",
			filters={"reference_doctype": doctype, "reference_name": name},
			fields=["name", "subject", "content", "recipients"],
		)  # nosemgrep: system context in a test, no permission to check

	def test_overdue_invoice_reminder_sends_once_what_was_approved(self):
		user, routine = self.agent_and_routine("overdue_invoice_reminder")
		email = f"{self.marker}@example.com"
		name = f"{self.marker}-INV"
		frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"name": name,
				"customer": f"{self.marker} Traders",
				"contact_email": email,
				"outstanding_amount": 1250.5,
				"due_date": FAR_PAST,
				"status": "Overdue",
				"docstatus": 1,
			}
		).db_insert()
		model = self.model_for_each(
			lambda item: (
				f"Payment reminder for {item['name']}",
				f"Dear {item['customer']},\n\nPlease pay {item['outstanding_amount']}.\nThanks",
			)
		)
		run, row = self.run_to_gate(user, routine, model)
		with _as(user):
			approval = api_routines.get_run(run)["data"]["approval"]
		mine = [i for i in approval["items"] if i["change"].endswith(f"Sales Invoice {name}")]
		self.assertEqual(len(mine), 1)
		self.assertIn(email, mine[0]["change"], "the address is the invoice's own contact")
		self.assertTrue(any("Will send" in line and "Sales Invoice" in line for line in approval["will"]))
		self.assertEqual(self.mails_about("Sales Invoice", name), [], "nothing is sent before approval")
		done = self.approve(user, run, row)
		self.assertEqual(done.status, "completed", done.error)
		(sent,) = self.mails_about("Sales Invoice", name)
		self.assertEqual(sent.subject, mine[0]["subject"])
		plain = frappe.utils.strip_html(sent.content)
		for line in filter(None, mine[0]["text"].split("\n")):
			self.assertIn(line, plain)
		self.assertIn(email, sent.recipients)
		self.assertEqual(frappe.db.count("Email Queue Recipient", {"recipient": email}), 1)

	def test_overdue_invoice_without_email_is_set_aside_and_the_other_is_offered(self):
		user, routine = self.agent_and_routine("overdue_invoice_reminder")
		good, bare = f"{self.marker}-GOOD", f"{self.marker}-BARE"
		for name, email in ((good, f"{self.marker}@example.com"), (bare, None)):
			frappe.get_doc(
				{
					"doctype": "Sales Invoice",
					"name": name,
					"customer": f"{self.marker} Traders",
					"contact_email": email,
					"outstanding_amount": 10,
					"due_date": FAR_PAST,
					"status": "Overdue",
					"docstatus": 1,
				}
			).db_insert()
		asked = []
		writes = self.model_for_each(
			lambda item: (asked.append(item["name"]) or "Reminder", "Please pay.\nThanks")
		)
		run, row = self.run_to_gate(user, routine, writes)
		self.assertEqual([n for n in asked if n.startswith(self.marker)], [good])
		with _as(user):
			data = api_routines.get_run(run)["data"]
		self.assertEqual(
			[i["change"].rsplit(" ", 1)[1] for i in data["approval"]["items"] if self.marker in i["change"]],
			[good],
		)
		sentence = f"Sales Invoice {bare} has no contact email. Add one to the sales invoice, then run again."
		self.assertIn(sentence, [e for x in data["exceptions"] for e in x["errors"]])

	def test_sales_quotation_followup_sends_once_what_was_approved(self):
		user, routine = self.agent_and_routine("sales_quotation_followup")
		email = f"{self.marker}@example.com"
		name = f"{self.marker}-QTN"
		frappe.get_doc(
			{
				"doctype": "Quotation",
				"name": name,
				"party_name": f"{self.marker} Buyer",
				"contact_email": email,
				"grand_total": 900,
				"transaction_date": FAR_PAST,
				"status": "Open",
				"docstatus": 1,
			}
		).db_insert()
		model = self.model_for_each(
			lambda item: (f"About quotation {item['name']}", "Hello,\nDo you have questions?\nThanks")
		)
		run, row = self.run_to_gate(user, routine, model)
		with _as(user):
			approval = api_routines.get_run(run)["data"]["approval"]
		mine = [i for i in approval["items"] if i["change"].endswith(f"Quotation {name}")]
		self.assertEqual(len(mine), 1)
		done = self.approve(user, run, row)
		self.assertEqual(done.status, "completed", done.error)
		(sent,) = self.mails_about("Quotation", name)
		self.assertEqual(sent.subject, mine[0]["subject"])
		plain = frappe.utils.strip_html(sent.content)
		for line in filter(None, mine[0]["text"].split("\n")):
			self.assertIn(line, plain)
		self.assertIn(email, sent.recipients)
		self.assertEqual(frappe.db.count("Email Queue Recipient", {"recipient": email}), 1)

	def test_low_stock_alert_tells_the_owner_without_asking(self):
		# Reads never ask (M-104): the template has no change, so it runs straight through.
		user, routine = self.agent_and_routine("low_stock_alert")
		bin_name = f"{self.marker}-BIN"
		item, warehouse = f"{self.marker}-ITEM", f"{self.marker} - WH"
		frappe.get_doc(
			{
				"doctype": "Bin",
				"name": bin_name,
				"item_code": item,
				"warehouse": warehouse,
				"actual_qty": -1000000,
			}
		).db_insert()
		run = runner.start(routine, trigger="manual", run_user=user)
		runner.execute(run)
		done = frappe.db.get_value("Jarvis Routine Run", run, "*", as_dict=True)
		self.assertEqual(done.status, "completed", done.error)
		self.assertFalse(done.approval_request)
		steps = frappe.get_all(
			"Jarvis Routine Run Step", filters={"run": run}, fields=["step", "status"], order_by="step_no asc"
		)  # nosemgrep: system context in a test
		self.assertEqual([(s.step, s.status) for s in steps], [("erp.list", "ok"), ("notify.owner", "ok")])


# --------------------------------------------------------------------------- #
# Amendments 9: the confirm card shows exactly what is saved
# --------------------------------------------------------------------------- #
CONNECTOR = "Jarvis Connector"
SKILL = "Jarvis Custom Skill"
POOL = "jarvis.chat.api.chat_picker_models"
NOT_FOUND = "This agent was not found, or it is not shared with you."


def drop_chat(conv: str) -> None:
	"""Raw deletes: pending action rows are server-written only."""
	frappe.db.rollback()
	frappe.db.delete("Jarvis Pending Action", {"conversation": conv})
	frappe.db.delete("Jarvis Chat Message", {"conversation": conv})
	frappe.db.delete("Jarvis Conversation", {"name": conv})
	frappe.db.commit()


class CardCase(BuilderCase):
	"""Parks a save through the real gate and reads the card and the sealed call."""

	def setUp(self):
		super().setUp()
		self._start(
			patch(POOL, return_value=[{"provider": "openai-codex", "model": "gpt-5.1"}]),
		)
		self.addCleanup(self._wipe_fixtures)

	def _wipe_fixtures(self):
		"""Raw deletes: ``delete_doc`` enqueues a job, and a busy test bench refuses it."""
		frappe.set_user("Administrator")
		connectors = frappe.get_all(CONNECTOR, filters={"key": ["like", "afb%"]}, pluck="name")
		if connectors:
			frappe.db.delete("Jarvis Connector Action", {"parent": ["in", connectors]})
			frappe.db.delete(CONNECTOR, {"name": ["in", connectors]})
		frappe.db.delete(SKILL, {"skill_name": "afb-check"})

	def park(self, tool, args, user=OWNER):
		"""``(result, card, sealed args, token)`` of one park; nothing may be written."""
		patcher, captured = _spy_mint()
		with _as(user), patch("jarvis.api.dispatch") as disp, patcher:
			r = api._run_tool(tool, args, conversation=self.main_chat(tool, args, user))
		self.assertFalse(disp.called, "the save ran before the person confirmed")
		kwargs = captured.get("kwargs") or {}
		card = (kwargs.get("preview") or {}).get("card")
		return r, card, kwargs.get("args"), captured.get("token")

	def main_chat(self, tool, args, user):
		"""A new routine is proposed only in a saved chat: its page reads the parked row."""
		if tool != "save_routine" or args.get("routine"):
			return None
		with _as(user):
			conv = frappe.get_doc({"doctype": "Jarvis Conversation", "title": "af main chat"})
			conv.insert(ignore_permissions=True)
		self.addCleanup(drop_chat, conv.name)  # parking commits the card and its chat
		return conv.name

	def parked(self, tool, args, user=OWNER):
		r, card, sealed, token = self.park(tool, args, user)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertIsInstance(card, dict, "a save must park a structured card")
		return card, sealed, token

	def refused(self, tool, args, user=OWNER):
		r, _card, _sealed, token = self.park(tool, args, user)
		self.assertFalse(r["ok"], r)
		self.assertIsNone(token, "a card was parked for a call that must be refused")
		return r["error"]["message"]

	def connector(self, key="afbgithub", actions=("list_repos", "create_issue")):
		with _as("Administrator"):
			doc = frappe.get_doc(
				{
					"doctype": CONNECTOR,
					"key": key,
					"label": f"AF {key}",
					"scope": "Shared",
					"enabled": 1,
					"base_url": "https://example.invalid/mcp",
					"allowed_actions": [{"action": a, "allowed": 1} for a in actions],
				}
			).insert()
		return doc.name

	def skill(self, slug="afb-check", owner=OWNER):
		with _as(owner):
			doc = frappe.get_doc(
				{
					"doctype": SKILL,
					"skill_name": slug,
					"description": "Checks a GST return.",
					"instructions": "Check it.",
					"scope": "User",
					"enabled": 1,
				}
			).insert()
		return doc.name


class TestAgentSaveCard(CardCase):
	def test_card_lists_every_tool_and_flags_write_tools(self):
		card, sealed, _token = self.parked(
			"save_agent",
			{
				"agent_name": "Helper",
				"instructions": "Help with quotes.",
				"tools": ["get_list", "send_email", "get_doc", "create_doc", "get_list", "delete_doc"],
			},
		)
		self.assertEqual((card["kind"], card["action"]), ("agent", "create"))
		self.assertEqual(card["tools"]["read"], ["get_doc", "get_list"])
		self.assertEqual(card["tools"]["write"], ["create_doc", "delete_doc", "send_email"])
		self.assertEqual(card["tools"]["count"], 7, "five picks and the two routine tools")
		self.assertEqual(card["tools"]["routines"], ["propose_routine", "save_routine"])
		self.assertTrue(card["tools"]["changed"])
		self.assertEqual(sealed["tools"], ["create_doc", "delete_doc", "get_doc", "get_list", "send_email"])

	def test_card_shows_instructions_model_connector_actions_and_skills(self):
		conn = self.connector()
		skill_docname = self.skill()
		brief = "Follow up on quotes. " * 500  # about 10,500 characters: shown whole
		card, sealed, _token = self.parked(
			"save_agent",
			{
				"agent_name": "Helper",
				"instructions": brief,
				"tools": ["get_list"],
				"connector_actions": [
					{"connector": conn, "action": "create_issue"},
					{"connector": conn, "action": "list_repos"},
				],
				"skills": ["afb-check", "afb-check"],
				"model_ref": "openai-codex/gpt-5.1",
			},
		)
		self.assertEqual(card["instructions"]["text"], brief.strip())
		self.assertEqual(card["model"], "openai-codex/gpt-5.1")
		self.assertEqual(
			card["connector_actions"]["items"],
			[
				{"connector": conn, "label": "AF afbgithub", "action": "create_issue"},
				{"connector": conn, "label": "AF afbgithub", "action": "list_repos"},
			],
		)
		self.assertEqual(card["skills"]["items"], ["afb-check"])
		self.assertEqual(sealed["skills"][0]["name"], "afb-check")
		self.assertEqual(sealed["skills"][0]["body"], "Check it.")
		self.assertEqual(sealed["skills"][0]["copied_from"], skill_docname)
		self.assertTrue(card["memory"])
		# No model named: the card says so.
		plain, _sealed, _token = self.parked("save_agent", {"agent_name": "Plain", "tools": ["get_list"]})
		self.assertEqual(plain["model"], "Workspace default")
		self.assertEqual(plain["instructions"]["text"], api_agents.DEFAULT_BRIEF.format(name="Plain"))

	def test_card_shows_each_new_or_changed_skill_with_one_line(self):
		"""UX-2: the person reads what a skill is for, not only its name; a kept skill
		gets no note, a long description is cut to one short line."""
		tone = {"name": "reminder-tone", "description": "Polite tone.", "body": "Be polite."}
		greet = {
			"name": "greeting-style",
			"description": "Start with the name.",
			"body": "Say hi, then the name.",
		}
		card, _sealed, _token = self.parked(
			"save_agent", {"agent_name": "Skilled", "tools": ["get_list"], "skills": [tone, greet]}
		)
		self.assertEqual(card["skills"]["items"], ["reminder-tone", "greeting-style"])
		self.assertEqual(
			card["skills"]["notes"],
			[
				{"name": "reminder-tone", "description": "Polite tone.", "change": "new"},
				{"name": "greeting-style", "description": "Start with the name.", "change": "new"},
			],
		)
		target = self.make_agent(
			agent_name="Skilled agent",
			enabled=1,
			own_skills=[
				{"skill_name": "reminder-tone", "description": "Polite tone.", "body": "Be polite."},
				{"skill_name": "greeting-style", "description": "Old.", "body": "Hi."},
			],
		)
		long_line = "Say hello first. " * 15  # 255 characters: under the 300 cap, over one line
		changed = {"name": "greeting-style", "description": long_line, "body": "Say hi, then the name."}
		card, _sealed, _token = self.parked("save_agent", {"agent": target.name, "skills": [tone, changed]})
		self.assertEqual(card["skills"]["items"], ["reminder-tone", "greeting-style"])
		[note] = card["skills"]["notes"]
		self.assertEqual((note["name"], note["change"]), ("greeting-style", "changed"))
		self.assertLessEqual(len(note["description"]), builder.SKILL_LINE)
		self.assertTrue(note["description"].endswith("..."))
		self.assertNotIn("\n", note["description"])

	def test_card_says_on_or_off(self):
		on, sealed, _token = self.parked("save_agent", {"agent_name": "On by default", "tools": ["get_list"]})
		self.assertIs(on["enabled"], True)
		self.assertEqual(sealed["enabled"], 1)
		off, sealed_off, _token = self.parked(
			"save_agent", {"agent_name": "Off", "tools": ["get_list"], "enabled": False}
		)
		self.assertIs(off["enabled"], False)
		self.assertEqual(sealed_off["enabled"], 0)
		self.assertIn("switched on", builder.describe_save("save_agent", sealed))
		self.assertIn("switched off", builder.describe_save("save_agent", sealed_off))

	def test_update_card_names_the_real_target_and_that_it_is_shared(self):
		target = self.make_agent(
			agent_name="Payroll bot",
			visibility="Shared",
			access=[
				{"principal_type": "User", "principal": OTHER},
				{"principal_type": "Role", "principal": "Sales User"},
			],
			enabled=1,
		)
		card, sealed, _token = self.parked(
			"save_agent", {"agent": target.name, "agent_name": "Foo", "tools": ["get_list", "send_email"]}
		)
		self.assertEqual(card["action"], "update")
		self.assertEqual(card["agent"], target.name)
		self.assertEqual((card["current_name"], card["name"]), ("Payroll bot", "Foo"))
		self.assertEqual(card["shared_with"], 2)
		self.assertIs(card["enabled"], True)
		self.assertTrue(card["tools"]["changed"])
		self.assertEqual(card["tools"]["write"], ["send_email"])
		# Only what changes, plus counts for the rest.
		self.assertFalse(card["instructions"]["changed"])
		self.assertEqual(card["instructions"]["text"], "")
		self.assertEqual(card["skills"], {"changed": False, "count": 0, "items": [], "notes": []})
		self.assertEqual(sealed["agent"], target.name)
		self.assertNotIn("instructions", sealed)
		with _as(OWNER):
			line = builder.describe_save("save_agent", sealed)
		self.assertNotIn(
			"Payroll bot", builder.describe_save("save_agent", sealed), "a stranger learns no name"
		)
		self.assertIn("Payroll bot", line)
		self.assertIn("Foo", line)

	def test_tools_as_json_string_are_shown(self):
		card, sealed, _token = self.parked(
			"save_agent", {"agent_name": "Mailer", "tools": '["send_email", "get_list", "send_email"]'}
		)
		self.assertEqual(card["tools"]["write"], ["send_email"])
		self.assertEqual(card["tools"]["read"], ["get_list"])
		self.assertEqual(sealed["tools"], ["get_list", "send_email"])
		self.assertIn("with 2 tools", builder.describe_save("save_agent", sealed))

	def test_saved_agent_equals_the_card(self):
		from jarvis.chat.pending_actions import _seal

		raw = {
			"agent_name": "  Quote \n helper  ",
			"instructions": "  Follow up on quotes.  ",
			"tools": '["send_email", "get_list", "get_list"]',
		}
		card, sealed, token = self.parked("save_agent", raw)
		# The call the model made changes after the park: the sealed form is what runs.
		raw["tools"] = '["delete_doc"]'
		raw["instructions"] = "Delete everything."
		with _as(OWNER):
			self.assertEqual(builder.precheck("save_agent", sealed), sealed, "the sealed form is final")
			done = confirm_tool(token)
		self.assertTrue(done["ok"], done)
		row = frappe.db.get_value(DOCTYPE, {"owner": OWNER}, "*", as_dict=True)
		self.assertEqual(row.agent_name, card["name"])
		self.assertEqual(row.instructions, card["instructions"]["text"])
		self.assertEqual(json.loads(row.tools_json), sorted(card["tools"]["read"] + card["tools"]["write"]))
		self.assertEqual(row.enabled, 1 if card["enabled"] else 0)
		self.assertEqual(row.model_ref or "", "")
		self.assertEqual(bool(row.memory_enabled), card["memory"])
		# A card edited after the seal never runs.
		stored = frappe._dict(
			name="PA-1", kind="chat", tool="save_agent", card=card, preview={"card": card}, summary=""
		)
		stored.sealed_call = _seal.seal_call(stored, sealed, [])
		_seal.unseal_call(stored)
		stored.card = {**card, "tools": {**card["tools"], "write": []}}
		with self.assertRaises(_seal.SealError):
			_seal.unseal_call(stored)

	def test_label_with_markup_or_newlines_is_refused_or_cleaned(self):
		message = self.refused(
			"save_agent", {"agent_name": "<img src=x onerror=alert(1)>", "tools": ["get_list"]}
		)
		self.assertIn("angle brackets", message)
		self.assertEqual(self.agents(), 0)
		card, sealed, _token = self.parked(
			"save_agent", {"agent_name": "Line one\nLine‮ two\x07\t  end", "tools": ["get_list"]}
		)
		self.assertEqual(card["name"], "Line one Line two end")
		self.assertEqual(sealed["agent_name"], "Line one Line two end")
		long_card, _sealed, _token = self.parked(
			"save_agent", {"agent_name": "A" * 300, "tools": ["get_list"]}
		)
		self.assertEqual(len(long_card["name"]), 140)
		agent = self.make_agent(tools_json=MAIL_TOOLS, enabled=1, agent_name="Mail agent")
		self.refused("save_routine", {"agent": agent.name, **SALES_ARGS, "title": "Hi <b>there</b>"})
		steps = [
			{
				"step": "erp.list",
				"label": "<script>",
				"out": "n",
				"params": {"doctype": "Note", "fields": ["name"]},
			}
		]
		self.refused("save_routine", {"agent": agent.name, "title": "Notes", "steps": steps})
		routine, sealed_routine, _token = self.parked(
			"save_routine", {"agent": agent.name, **SALES_ARGS, "title": "Quotes\n\nevery​ day " + "x" * 200}
		)
		self.assertEqual(len(routine["title"]), 140)
		self.assertTrue(routine["title"].startswith("Quotes every day x"))
		self.assertEqual(sealed_routine["title"], routine["title"])


class TestRoutineSaveCard(CardCase):
	def setUp(self):
		super().setUp()
		self.agent = self.make_agent(tools_json=MAIL_TOOLS, enabled=1)

	def test_ask_first_from_the_tool_reaches_the_check_the_card_the_page_save_and_the_listing(self):
		steps = [
			{
				"step": "erp.list",
				"out": "q",
				"params": {"doctype": "ToDo", "fields": ["name", "description"]},
			},
			{
				"step": "erp.create_draft",
				"params": {"doctype": "ToDo", "values_from": "q", "fields": ["description"]},
			},
		]
		args = {"agent": self.agent.name, "title": "Copy to dos", "steps": steps, "ask_first": True}
		self.agent = frappe._dict(self.agent)
		frappe.db.set_value(DOCTYPE, self.agent.name, "tools_json", '["get_list", "create_doc"]')
		out = self.tool("propose_routine", **args)
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["changes"], "Changes: asks you first")
		card, sealed, token = self.parked("save_routine", args)
		self.assertIn("Changes: asks you first.", card["will"])
		self.assertIs(sealed["ask_first"], True)
		with _as(OWNER):
			# A new routine is saved on its page, never by a confirm (owner, 2026-12-23).
			self.assertFalse(confirm_tool(token)["ok"])
			saved = api_routine_editor.save_routine_proposal(
				token, sealed["title"], json.dumps(sealed["steps"]), ask_first=1
			)["data"]
		self.assertEqual(saved["saved"], 1, saved)
		name = frappe.db.get_value(ROUTINE, {"title": "Copy to dos", "routine_owner": OWNER}, "name")
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "ask_first"), 1)
		from jarvis.agents import self_routines

		with _as(OWNER):
			(entry,) = [
				r for r in self_routines.list_routines(self.agent.name, OWNER) if r["routine"] == name
			]
		self.assertEqual(entry["changes"], "Changes: asks you first")
		self.assertIn("Create a draft ToDo for each item of step 1", entry["steps"][1])
		# without it, the default runs by itself
		out = self.tool("propose_routine", **{**args, "ask_first": None, "title": "Other"})
		self.assertEqual(out["changes"], "Changes: runs by itself")

	def test_routine_card_shows_agent_trigger_steps_and_will_lines(self):
		card, sealed, _token = self.parked("save_routine", {"agent": self.agent.name, **SALES_ARGS})
		self.assertEqual(card["kind"], "routine")
		self.assertEqual(card["title"], "Quotation follow-up")
		self.assertEqual(
			(card["agent"], card["agent_name"], card["agent_owner"]),
			(self.agent.name, "Overdue invoices", ""),
		)
		trigger = card["trigger"]
		self.assertEqual((trigger["type"], trigger["cron"]), ("schedule", "0 9 * * 1-5"))
		self.assertTrue(trigger["next_run"])
		self.assertEqual(trigger["schedule_text"], "Every weekday at 9:00 AM")
		self.assertEqual(trigger["text"], "Every weekday at 9:00 AM", "plain words, no cron string")
		self.assertNotIn("0 9", trigger["text"])
		self.assertIs(trigger["schedule_custom"], False)
		self.assertNotIn("Asia/", trigger["text"], "the person's own time zone is not repeated")
		self.assertEqual(len(card["steps"]), 3)
		self.assertTrue(card["steps"][0].startswith("Find open quotations: "))
		self.assertIn("Quotation", card["steps"][0])
		self.assertEqual(
			card["will"], ["Will send emails about Quotation records.", "Changes: asks you first."]
		)
		self.assertEqual(card["changes"], "Changes: asks you first")
		self.assertEqual((card["max_items"], card["max_model_calls"]), (50, 60))
		self.assertIs(card["enabled"], False)
		# The sealed call is the concrete routine: no template left to resolve at confirm.
		self.assertNotIn("template", sealed)
		self.assertEqual(len(sealed["steps"]), 3)
		self.assertIs(sealed["ask_first"], True)
		self.assertEqual(sealed["trigger"]["cron"], "0 9 * * 1-5")
		with _as(OWNER):
			self.assertEqual(builder.precheck("save_routine", sealed), sealed)

	def test_a_schedule_the_helper_cannot_say_is_custom_with_the_raw_text_kept_apart(self):
		args = {
			"agent": self.agent.name,
			"title": "Twice a week",
			"steps": [{"step": "erp.list", "out": "n", "params": {"doctype": "Note", "fields": ["name"]}}],
			"trigger": {"type": "schedule", "cron": "0 9 * * 1-3"},
		}
		card, _sealed, _token = self.parked("save_routine", args)
		trigger = card["trigger"]
		self.assertEqual(trigger["text"], "On a custom schedule")
		self.assertEqual(trigger["schedule_text"], "On a custom schedule")
		self.assertIs(trigger["schedule_custom"], True)
		self.assertEqual(trigger["cron"], "0 9 * * 1-3", "the raw text stays beside it for the small line")

	def test_a_time_zone_is_named_only_when_it_is_not_the_persons_own(self):
		own = schedule_text.own_timezone()
		other = "Pacific/Auckland" if own != "Pacific/Auckland" else "America/New_York"
		args = {
			"agent": self.agent.name,
			"title": "Elsewhere",
			"steps": [{"step": "erp.list", "out": "n", "params": {"doctype": "Note", "fields": ["name"]}}],
			"trigger": {"type": "schedule", "cron": "0 9 * * *", "timezone": other},
		}
		card, _sealed, _token = self.parked("save_routine", args)
		self.assertEqual(card["trigger"]["text"], f"Every day at 9:00 AM ({other})")

	def test_routine_card_for_a_document_event_on_a_shared_agent(self):
		shared = self.make_agent(
			tools_json=MAIL_TOOLS,
			enabled=1,
			agent_name="Shared helper",
			visibility="Shared",
			access=[{"principal_type": "User", "principal": OTHER}],
		)
		args = {
			"agent": shared.name,
			"title": "New notes",
			"steps": [{"step": "erp.list", "out": "n", "params": {"doctype": "Note", "fields": ["name"]}}],
			"trigger": {
				"type": "document_event",
				"event_doctype": "Note",
				"event": "after_insert",
				"event_condition": {"title": "Open"},
			},
		}
		card, _sealed, _token = self.parked("save_routine", args, user=OTHER)
		self.assertEqual(card["agent_owner"], frappe.db.get_value("User", OWNER, "full_name") or OWNER)
		trigger = card["trigger"]
		self.assertEqual(
			(trigger["type"], trigger["doctype"], trigger["event"]),
			("document_event", "Note", "after_insert"),
		)
		self.assertIn("title", trigger["condition"])
		self.assertEqual(card["will"], [])

	def test_template_answer_bounds(self):
		template = templates.get_template("low_stock_alert")
		for bad in (True, float("inf"), -1, 1_000_001, "many", 2.5):
			with self.subTest(answer=bad), self.assertRaisesRegex(frappe.ValidationError, "whole number"):
				templates.render(template, {"threshold": bad})
		self.assertEqual(
			templates.render(template, {"threshold": "12"})["steps"][0]["params"]["filters"],
			{"actual_qty": ["<", 12]},
		)
		stocker = self.make_agent(tools_json='["get_list"]', enabled=1, agent_name="Stocker")
		out = self.tool(
			"propose_routine",
			agent=stocker.name,
			template="low_stock_alert",
			answers={"threshold": float("inf")},
		)
		self.assertFalse(out["valid"])
		self.assertIn("whole number", out["problems"][0])

	def test_non_string_step_fields_are_plain_refusals(self):
		step = {"step": "erp.list", "out": "n", "params": {"doctype": "Note", "fields": ["name"]}}
		cases = {
			"out": {"title": "X", "steps": [{**step, "out": 5}]},
			"label": {"title": "X", "steps": [{**step, "label": {"x": 1}}]},
			"title": {"title": ["X"], "steps": [step]},
			"cron": {"title": "X", "steps": [step], "trigger": {"type": "schedule", "cron": 5}},
			"agent": {"title": "X", "steps": [step], "agent": ["A"]},
		}
		for field, args in cases.items():
			with self.subTest(field=field):
				out = self.tool("propose_routine", **{"agent": self.agent.name, **args})
				self.assertFalse(out["valid"], out)
				self.assertTrue(out["problems"][0])
		for bad in ({"agent_name": 5}, {"instructions": 5}, {"model_ref": ["openai/x"]}):
			with self.subTest(bad=bad):
				message = self.refused("save_agent", {"agent_name": "Typed", "tools": ["get_list"], **bad})
				self.assertIn("must be text", message)

	def test_missing_and_unshared_agent_read_the_same(self):
		private = self.make_agent(tools_json=MAIL_TOOLS, enabled=1, agent_name="Private one")
		missing = self.tool("propose_routine", user=OTHER, agent="no-such-agent", **SALES_ARGS)
		hidden = self.tool("propose_routine", user=OTHER, agent=private.name, **SALES_ARGS)
		self.assertEqual(missing["problems"], [builder.ROUTINE_AGENT_NOT_FOUND])
		self.assertEqual(hidden["problems"], [builder.ROUTINE_AGENT_NOT_FOUND])
		self.assertTrue(builder.ROUTINE_AGENT_NOT_FOUND.startswith(NOT_FOUND))

	def test_an_agent_is_found_by_id_or_by_its_unique_name(self):
		agent = self.make_agent(tools_json=MAIL_TOOLS, enabled=1, agent_name="Names Unique")
		for given in (agent.name, "Names Unique", "  names unique "):
			with self.subTest(given=given):
				out = self.tool("propose_routine", agent=given, **SALES_ARGS)
				self.assertTrue(out["valid"], out)
				self.assertTrue(out.get("problems") in (None, []), out)

	def test_the_agent_name_saves_the_routine_on_the_agent_id(self):
		agent = self.make_agent(tools_json=MAIL_TOOLS, enabled=1, agent_name="Names Save")
		with _as(OWNER):
			resolved = builder._require_agent("names save", OWNER)
		self.assertEqual(resolved, agent.name)

	def test_an_ambiguous_agent_name_is_not_found(self):
		self.make_agent(tools_json=MAIL_TOOLS, enabled=1, agent_name="Twin")
		# Old data can still hold two of one name (w74 has no database key): set it straight in the row.
		twin = self.make_agent(tools_json=MAIL_TOOLS, enabled=1, agent_name="Twin Other")
		frappe.db.set_value(DOCTYPE, twin.name, "agent_name", "Twin")
		out = self.tool("propose_routine", agent="Twin", **SALES_ARGS)
		self.assertEqual(out["problems"], [builder.ROUTINE_AGENT_NOT_FOUND])

	def test_another_persons_agent_name_is_not_found(self):
		self.make_agent(tools_json=MAIL_TOOLS, enabled=1, agent_name="Hers Alone")
		out = self.tool("propose_routine", user=OTHER, agent="Hers Alone", **SALES_ARGS)
		self.assertEqual(out["problems"], [builder.ROUTINE_AGENT_NOT_FOUND])

	def test_routine_cap_per_owner_per_agent(self):
		row = {
			"step_no": 1,
			"step": "erp.list",
			"params_json": json.dumps({"doctype": "Note", "fields": ["name"]}),
			"out": "n",
		}
		with _as(OWNER):
			for i in range(routine_store.MAX_PER_AGENT):
				routine_store.save_routine(
					{"agent": self.agent.name, "title": f"R {i}", "steps": [dict(row)]}, owner=OWNER
				)
			with self.assertRaisesRegex(frappe.ValidationError, "already has 20 of your routines"):
				routine_store.save_routine(
					{"agent": self.agent.name, "title": "One more", "steps": [dict(row)]}, owner=OWNER
				)
		message = self.refused("save_routine", {"agent": self.agent.name, **SALES_ARGS})
		self.assertEqual(message, "This agent already has 20 of your routines. Delete one first.")
		self.assertEqual(self.routines(), 20)
		# Another person's routines on a shared agent have their own room.
		shared = self.make_agent(
			tools_json=MAIL_TOOLS,
			enabled=1,
			agent_name="Shared",
			visibility="Shared",
			access=[{"principal_type": "User", "principal": OTHER}],
		)
		with _as(OTHER):
			routine_store.save_routine(
				{"agent": shared.name, "title": "Mine", "steps": [dict(row)]}, owner=OTHER
			)
