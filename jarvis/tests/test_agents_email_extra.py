"""W70 (PICK-2): email as an agent extra.

The owner switches "Email" on per agent (``email_enabled``, off by default). While it is on, a
level agent and its routines get ``send_email``. Every send asks first: in the agent's chat in
every mode (``api._AGENT_ALWAYS_CARD``), and in a routine even when it runs by itself
(``runner._prepare``). The card names each recipient."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.utils import now_datetime

from jarvis import api
from jarvis.agents import api_agents, card, door, routine_store, runner, step_registry
from jarvis.agents import steps as S
from jarvis.chat import user_agents
from jarvis.chat.confirm_card import build_card
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as
from jarvis.tests.test_agents_abilities import AbilityCase
from jarvis.tests.test_agents_card import WEB_KEY
from jarvis.tests.test_confirm_gate import _spy_mint
from jarvis.tools import _agent_run_ctx

CHANGE = user_agents.LEVEL_CHANGE
TO = "w70-customer@example.com"
MAIL = {"recipients": TO, "subject": "Your invoice", "content": "Please pay.", "doctype": "ToDo"}
OUTGOING = "jarvis.tools.send_email.require_outgoing_account"
EMAIL_LINE = "Send emails from your own email account, each one after you say yes"


def _row(agent) -> frappe._dict:
	return frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True)


class TestEmailSwitch(AbilityCase):
	def test_off_by_default_means_no_tool(self):
		row = _row(self.level_agent(CHANGE))
		self.assertFalse(user_agents.addon_on(row, user_agents.ADDON_EMAIL))
		self.assertNotIn("send_email", user_agents.effective_tools(row))
		self.assertNotIn(EMAIL_LINE, card.level_lines(CHANGE, user_agents.ability_tools(row)))

	def test_on_means_the_tool_is_there(self):
		row = _row(self.level_agent(CHANGE, email_enabled=1))
		self.assertIn("send_email", user_agents.effective_tools(row))
		self.assertIn(EMAIL_LINE, card.level_lines(CHANGE, user_agents.ability_tools(row)))

	def test_a_row_without_the_field_reads_as_off(self):
		self.assertFalse(user_agents.addon_on({"ability_level": CHANGE}, user_agents.ADDON_EMAIL))
		self.assertNotIn("send_email", user_agents.addon_tools({"ability_level": CHANGE}))

	def test_a_custom_agent_keeps_its_own_picks(self):
		picked = self.make_agent(
			agent_name="W70 picked", tools_json='["get_list", "send_email"]', ability_level="Custom"
		)
		self.assertIn("send_email", user_agents.effective_tools(_row(picked)))
		switched = self.make_agent(
			agent_name="W70 switched", tools_json='["get_list"]', ability_level="Custom", email_enabled=1
		)
		self.assertNotIn("send_email", user_agents.effective_tools(_row(switched)))

	def test_the_agent_hears_the_switch_is_off(self):
		agent = self.level_agent(CHANGE)
		key = WEB_KEY.format(agent.agent_id)
		self.assertEqual(user_agents.tool_refusal(key, OWNER, "send_email"), user_agents.EMAIL_OFF)
		frappe.db.set_value(DOCTYPE, agent.name, "email_enabled", 1)
		self.assertIsNone(user_agents.tool_refusal(key, OWNER, "send_email"))

	def test_update_agent_saves_the_switch_and_the_dto_shows_it(self):
		dto = self.api(api_agents.create_agent, OWNER, "Mailer")
		self.assertIs(dto["email_enabled"], False)
		self.assertNotIn("send_email", dto["tools"])
		out = self.api(api_agents.update_agent, OWNER, dto["name"], email_enabled=1)
		self.assertIs(out["email_enabled"], True)
		self.assertIn("send_email", out["tools"])
		self.assertIn(EMAIL_LINE, out["abilities"])
		# the owner's hint: whether an outgoing account can send for them
		self.assertIsInstance(out["email_ready"], bool)
		self.assertEqual(frappe.db.get_value(DOCTYPE, dto["name"], "email_enabled"), 1)

	def test_email_ready_follows_the_outgoing_account(self):
		dto = self.api(api_agents.create_agent, OWNER, "Mailer")
		with patch(OUTGOING, side_effect=frappe.OutgoingEmailError("none")):
			out = self.api(api_agents.get_agent, OWNER, dto["name"])
		self.assertIs(out["email_ready"], False)
		with patch(OUTGOING):
			out = self.api(api_agents.get_agent, OWNER, dto["name"])
		self.assertIs(out["email_ready"], True)

	def test_a_routine_step_without_the_switch_names_the_switch(self):
		self.assertEqual(
			step_registry.missing_tools_sentence(CHANGE, ["send_email"], 2), user_agents.EMAIL_OFF
		)
		other = step_registry.missing_tools_sentence(CHANGE, ["send_email", "call_connector"], 2)
		self.assertNotEqual(other, user_agents.EMAIL_OFF)


class TestEmailAsksInEveryChatMode(AbilityCase):
	"""An agent's email parks a card in every mode, an approved skill run and "confirm all"
	included, and the card names the recipient."""

	def modes(self):
		fresh = str(now_datetime())
		return {
			"ordinary": {},
			"auto mode": {"auto_mode": 1},
			"armed macro": {"skip_confirmation": 1},
			"approved skill run": {"skill_autorun": 1, "skill_autorun_at": fresh},
			"confirm all": {"request_autorun": 1, "request_autorun_at": fresh},
		}

	def test_the_send_parks_in_every_mode(self):
		agent = self.level_agent(CHANGE, email_enabled=1)
		# An email has to be about a record that exists.
		todo = frappe.get_doc({"doctype": "ToDo", "description": "email-extra"}).insert().name
		for mode, flags in self.modes().items():
			with self.subTest(mode=mode):
				with _as(OWNER):
					conv = user_agents.open_conversation(_row(agent))
				if flags:
					frappe.db.set_value("Jarvis Conversation", conv, flags)
				_agent_run_ctx.set_session_key(
					frappe.db.get_value("Jarvis Conversation", conv, "session_key")
				)
				patcher, captured = _spy_mint()
				with (
					_as(OWNER),
					patch(OUTGOING),
					patch("jarvis.api.dispatch") as disp,
					patch("jarvis.api._run_covered_write") as covered,
					patcher,
				):
					result = api._run_tool("send_email", {**MAIL, "name": todo}, conversation=conv)
				covered.assert_not_called()
				self.assertFalse(disp.called, "the email was sent before the person said yes")
				self.assertEqual(result["data"]["status"], "pending_confirmation", result)
				self.assertEqual(captured["kwargs"]["conversation"], conv)

	def test_the_brake_covers_send_email_in_agent_chats_only(self):
		_agent_run_ctx.clear_session_key()
		self.assertFalse(api._agent_always_card("send_email"))
		agent = self.level_agent(CHANGE, email_enabled=1)
		_agent_run_ctx.set_session_key(WEB_KEY.format(agent.agent_id))
		self.assertTrue(api._agent_always_card("send_email"))

	def test_the_card_shows_the_recipient(self):
		shown = json.dumps(build_card("send_email", dict(MAIL), None), default=str)
		self.assertIn(TO, shown)


class TestEmailRoutineAsks(UserAgentCase):
	"""A routine that sends email waits for the owner's answer even set to "Run by itself"."""

	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self._start(patch("jarvis.agents.runner._commit"))
		self._start(patch("jarvis.agents.runner._enqueue"))
		self._start(patch("jarvis.agents.runner._sleep"))
		self.agent = self.make_agent(
			tools_json="[]", ability_level=CHANGE, enabled=1, email_enabled=1, schedule_prompt=""
		)
		keys = [door.budget_key(self.agent.name, user) for user in (OWNER, OTHER)]
		self.addCleanup(lambda: frappe.cache.delete(*keys))
		frappe.cache.delete(*keys)
		self.marker = f"w70-{frappe.generate_hash(length=8)}"
		with _as(OWNER):
			self.todo = (
				frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} invoice"}).insert().name
			)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def routine(self, **values) -> str:
		steps = [
			(
				"erp.list",
				{
					"doctype": "ToDo",
					"filters": {"name": self.todo},
					"fields": ["name", "owner", "description"],
				},
				"todos",
			),
			(
				"erp.send_email",
				{
					"input_from": "todos",
					"to_from": "owner",
					"subject_from": "description",
					"body_from": "description",
					"doctype": "ToDo",
					"name_from": "name",
				},
				"",
			),
		]
		rows = [
			{
				"step_no": i + 1,
				"step": step,
				"params_json": json.dumps(params),
				"out": out,
				"label": f"Step {i + 1}",
			}
			for i, (step, params, out) in enumerate(steps)
		]
		fields = {"agent": self.agent.name, "title": "W70 mail", "steps": rows, **values}
		return routine_store.save_routine(fields, owner=OWNER)

	def run_now(self, routine) -> frappe._dict:
		name = runner.start(routine, trigger="manual", run_user=OWNER)
		runner.execute(name)
		return frappe.db.get_value("Jarvis Routine Run", name, "*", as_dict=True)

	def snapshot(self, run) -> dict:
		state = json.loads(run.state_json or "{}")
		return next(iter((state.get(S.GATE_KEY) or {}).values()))

	def test_a_routine_send_parks_a_card_even_run_by_itself(self):
		routine = self.routine(ask_first=0)
		# the routine itself does not ask first: the email alone makes the card
		self.assertEqual(frappe.db.get_value("Jarvis Routine", routine, "ask_first"), 0)
		with patch(OUTGOING):
			run = self.run_now(routine)
		self.assertEqual(run.status, "waiting_approval")
		self.assertTrue(run.approval_request)
		snap = self.snapshot(run)
		self.assertTrue(snap["ask"])
		self.assertIn(runner.MAIL_ASKS, snap["will"])
		self.assertNotIn(runner.NO_MAIL_ACCOUNT, snap["will"])
		# the card names the recipient of each email
		self.assertIn(OWNER, snap["items"][0]["shown"]["change"])
		self.assertEqual(frappe.db.count("Communication", {"subject": f"{self.marker} invoice"}), 0)

	def test_no_outgoing_account_is_said_on_the_card(self):
		with patch(OUTGOING, side_effect=frappe.OutgoingEmailError("none")):
			run = self.run_now(self.routine(ask_first=0))
		self.assertEqual(run.status, "waiting_approval")
		self.assertIn(runner.NO_MAIL_ACCOUNT, self.snapshot(run)["will"])

	def test_saving_a_mail_routine_with_the_switch_off_names_the_switch(self):
		frappe.db.set_value(DOCTYPE, self.agent.name, "email_enabled", 0)
		with self.assertRaisesRegex(frappe.ValidationError, "Email is switched off"):
			self.routine(ask_first=1)

	def test_a_run_stops_when_the_switch_goes_off(self):
		routine = self.routine(ask_first=1)
		frappe.db.set_value(DOCTYPE, self.agent.name, "email_enabled", 0)
		self.assertEqual(step_registry.refused_tool(_steps_of(routine), self.agent.name), "send_email")


def _steps_of(routine: str) -> list:
	return frappe.get_all(
		"Jarvis Routine Step",
		filters={"parent": routine, "parenttype": "Jarvis Routine"},
		fields=["step_no", "idx", "step", "params_json", "out"],
	)


class TestEmailNeverInATemplate(AbilityCase):
	def test_a_custom_agents_mail_pick_is_left_out_with_a_line(self):
		from jarvis.agents.site_templates import strip

		picked = self.make_agent(
			agent_name="W72 picked", tools_json='["get_list", "send_email"]', ability_level="Custom"
		)
		built = strip.build(picked.name, OWNER)
		self.assertEqual(built.snapshot["agent"]["tools"], ["get_list"])
		self.assertIn(strip.EMAIL_LEFT_OUT, built.stripped)

	def test_the_use_path_drops_a_mail_tool_an_older_template_carries(self):
		from jarvis.agents import builder_template_use

		use = builder_template_use.Use()
		use.agent_name = "W72"
		fields = use._fields({"tools": ["get_list", "send_email"]}, [], {})
		self.assertEqual(fields["tools"], ["get_list"])


class TestEmailReadyClearsMessages(AbilityCase):
	def test_a_missing_account_leaves_no_message(self):
		def refuse(_to):
			frappe.msgprint("No outgoing email account")
			raise frappe.OutgoingEmailError

		frappe.local.message_log = []
		with patch(OUTGOING, side_effect=refuse):
			self.assertFalse(card._email_ready([1]))
		self.assertEqual(frappe.local.message_log, [])
