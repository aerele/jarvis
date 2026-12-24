"""An agent manages its own routines from its chat (Amendments 23 of docs/agents-framework-contract.md).

The owner, 2026-12-01: "asked to run the routine for testing, it refused ... then it asked me to
use agents page". Every action goes through the real gate (``api._run_tool``) in a real thread of
the agent. No model is called and no job runs: ``runner._enqueue`` is a fake.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis import api
from jarvis.agents import builder, door, parity, routine_store, runner, self_routines
from jarvis.chat import agent_persona, user_agents
from jarvis.chat.actions_api import confirm_tool
from jarvis.exceptions import PermissionDeniedError
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_abilities import AbilityCase
from jarvis.tests.test_agents_card import TELEGRAM_KEY
from jarvis.tests.test_agents_self_knowledge import SiteOffers, framework_of, stand_in
from jarvis.tests.test_confirm_gate import _spy_mint
from jarvis.tools import _agent_run_ctx

RUN = "Jarvis Routine Run"
ROUTINE = "Jarvis Routine"
CHANGE = user_agents.LEVEL_CHANGE
SHARED = {"visibility": "Shared", "access": [{"principal_type": "User", "principal": OTHER}]}


class SelfRoutineCase(AbilityCase):
	def setUp(self):
		super().setUp()
		self.agent = self.level_agent(CHANGE, **SHARED)
		self.enqueue = self._start(patch("jarvis.agents.runner._enqueue"))
		keys = [door.budget_key(self.agent.name, u) for u in (OWNER, OTHER)]
		self.addCleanup(lambda: frappe.cache.delete(*keys))
		frappe.cache.delete(*keys)
		self.mine = self.routine(OWNER, "Daily sales summary")

	def _start(self, patcher):
		mocked = patcher.start()
		self.addCleanup(patcher.stop)
		return mocked

	def routine(self, owner, title, agent=None, **values) -> str:
		step = {
			"step_no": 1,
			"step": "erp.list",
			"params_json": json.dumps({"doctype": "ToDo", "fields": ["name"], "limit": 5}),
			"out": "todos",
			"label": "Find to dos",
		}
		fields = {
			"agent": agent or self.agent.name,
			"title": title,
			"steps": [step],
			"trigger_type": "schedule",
			"cron": "0 8 * * *",
			**values,
		}
		return routine_store.save_routine(fields, owner=owner)

	def thread(self, user=OWNER, agent=None, **conv_values) -> str:
		"""A chat of ``user`` with the agent, as their browser opens it; its key is the session."""
		row = frappe.db.get_value(DOCTYPE, (agent or self.agent).name, "*", as_dict=True)
		with _as(user):
			conv = user_agents.open_conversation(row, **conv_values)
		_agent_run_ctx.set_session_key(frappe.db.get_value("Jarvis Conversation", conv, "session_key"))
		return conv

	def call(self, tool, args, user=OWNER, conv=None):
		"""``(result, token, card)`` of one call through the gate."""
		patcher, captured = _spy_mint()
		with _as(user), patcher:
			r = api._run_tool(tool, dict(args), conversation=conv)
		kwargs = captured.get("kwargs") or {}
		return r, captured.get("token"), (kwargs.get("preview") or {}).get("card")

	def confirm(self, token, user=OWNER):
		_agent_run_ctx.clear_session_key()  # a human click carries no agent session
		with _as(user):
			return confirm_tool(token)

	def runs(self, routine=None):
		return frappe.get_all(
			RUN, filters={"routine": routine or self.mine}, fields=["name", "status", "trigger", "run_user"]
		)

	def enabled(self, name=None):
		return frappe.db.get_value(ROUTINE, name or self.mine, "enabled")


class TestReads(SelfRoutineCase):
	def test_list_shows_state_and_runs_read_the_results(self):
		conv = self.thread()
		r, token, _card = self.call("propose_routine", {"action": "list"}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token)
		(entry,) = r["data"]["routines"]
		self.assertEqual((entry["routine"], entry["on"], entry["yours"]), (self.mine, False, True))
		self.assertTrue(entry["when"])
		r, _t, _c = self.call("save_routine", {"action": "run", "routine": "Daily sales summary"}, conv=conv)
		self.assertTrue(r["ok"], r)
		r, _t, _c = self.call("propose_routine", {"action": "runs", "routine": self.mine}, conv=conv)
		(run,) = r["data"]["runs"]
		self.assertEqual(run["state"], "Waiting to start.")
		self.assertEqual(run["told"], "", "nothing was told before the run ends")

	def test_runs_give_back_what_an_ended_run_told_the_person(self):
		"""She asks later, in any chat, about the message a run sent her: the agent must be able to read it."""
		conv = self.thread()
		r, _t, _c = self.call("save_routine", {"action": "run", "routine": "Daily sales summary"}, conv=conv)
		name = frappe.db.get_value("Jarvis Routine Run", {"routine": self.mine}, "name")
		frappe.db.set_value(
			"Jarvis Routine Run", name, {"status": "completed", "finished_at": frappe.utils.now()}
		)
		sent = "I replicated 1 of the 5 bugs. #34 is replicated."
		frappe.get_doc(
			{
				"doctype": "Jarvis Routine Run Step",
				"run": name,
				"step_no": 9,
				"step": "notify.owner",
				"status": "ok",
				"output_json": frappe.as_json({"sent_to": "x", "text": sent}),
			}
		).insert(ignore_permissions=True)
		r, _t, _c = self.call("propose_routine", {"action": "runs", "routine": self.mine}, conv=conv)
		(run,) = r["data"]["runs"]
		self.assertIn("#34 is replicated", run["told"])
		# it is the run's own text, so the agent gets it as data inside the untrusted fence
		self.assertNotEqual(run["told"].strip(), sent)
		self.assertIn("untrusted", run["told"].lower())
		# a Telegram group has other readers: the group read leaves the message out
		group = frappe._dict(
			agent=self.agent.name, user=OWNER, telegram={"account": "a", "sender": "s1", "chat": "g1"}
		)
		with _as(OWNER), patch.object(self_routines, "person_scope", return_value=group):
			answer = self_routines.read("runs", self.mine)
		self.assertNotIn("told", answer["runs"][0])
		self.assertEqual(answer["note"], self_routines.TOLD_IN_OWN_CHAT)

	def test_a_waiting_run_says_how_many_items_wait(self):
		words = self_routines.run_words(
			{
				"name": "R1",
				"routine": self.mine,
				"routine_title": "Daily sales summary",
				"status": "waiting_approval",
				"started_at": None,
				"finished_at": None,
				"steps": [],
				"error": None,
				"approval": {"items": [{}, {}, {}]},
			}
		)
		self.assertEqual(words["state"], "It is waiting for your answer: 3 changes.")


class TestNoCard(SelfRoutineCase):
	def test_run_now_starts_the_panels_run_without_a_card(self):
		conv = self.thread()
		r, token, _card = self.call("save_routine", {"action": "run", "routine": self.mine}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token, "run now parks no card")
		self.assertNotEqual(r["data"].get("status"), "pending_confirmation")
		(run,) = self.runs()
		self.assertEqual((run.trigger, run.run_user, run.status), ("manual", OWNER, "queued"))
		self.assertEqual(r["data"]["run"], run.name)
		self.enqueue.assert_called_with("jarvis.agents.runner.execute", run=run.name)
		self.assertEqual(r["data"]["note"], "Started. The result will appear in this chat.")
		state = json.loads(frappe.db.get_value(RUN, run.name, "state_json"))
		self.assertEqual(state["__chat__"], conv, "the run remembers the chat it came from")
		# the same one-run-at-a-time rule as the panel
		r, token, _card = self.call("save_routine", {"action": "run", "routine": self.mine}, conv=conv)
		self.assertFalse(r["ok"])
		self.assertIsNone(token)
		self.assertEqual(len(self.runs()), 1)

	def test_off_and_stop_need_no_card(self):
		routine_store.set_enabled(self.mine, True, owner=OWNER)
		conv = self.thread()
		r, token, _card = self.call("save_routine", {"action": "off", "routine": self.mine}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token)
		self.assertEqual(self.enabled(), 0)
		run = runner.start(self.mine, trigger="manual", run_user=OWNER)
		r, token, _card = self.call("save_routine", {"action": "stop", "routine": self.mine}, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertIsNone(token)
		self.assertEqual(frappe.db.get_value(RUN, run, "status"), "stopped")
		r, _t, _c = self.call("save_routine", {"action": "stop", "routine": self.mine}, conv=conv)
		self.assertFalse(r["ok"])
		self.assertIn("no run in progress", r["error"]["message"])


class TestCarded(SelfRoutineCase):
	def test_switch_on_parks_a_card_and_confirm_switches_it_on(self):
		conv = self.thread()
		r, token, card = self.call(
			"save_routine", {"action": "on", "routine": "Daily sales summary"}, conv=conv
		)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertEqual(self.enabled(), 0, "nothing changes before the confirm")
		self.assertEqual(card["kind"], "change")
		self.assertEqual(card["headline"], "Switch on routine Daily sales summary")
		self.assertIn("When", [row["label"] for row in card["rows"]])
		self.assertEqual(
			api._describe_call("save_routine", {"action": "on", "routine": self.mine}),
			"Switch on routine Daily sales summary",
		)
		done = self.confirm(token)
		self.assertTrue(done["ok"], done)
		self.assertEqual(self.enabled(), 1)

	def test_a_new_schedule_parks_a_card_and_confirm_saves_exactly_it(self):
		conv = self.thread()
		args = {
			"action": "schedule",
			"routine": self.mine,
			"trigger": {"type": "schedule", "cron": "30 7 * * 1-5"},
		}
		r, token, card = self.call("save_routine", args, conv=conv)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertEqual(frappe.db.get_value(ROUTINE, self.mine, "cron"), "0 8 * * *")
		labels = {row["label"]: row["value"] for row in card["rows"]}
		self.assertIn("New", labels)
		self.assertNotEqual(labels["New"], labels["Now"])
		self.assertTrue(self.confirm(token)["ok"])
		self.assertEqual(frappe.db.get_value(ROUTINE, self.mine, "cron"), "30 7 * * 1-5")

	def test_a_bad_schedule_parks_no_card(self):
		conv = self.thread()
		for trigger in ({"type": "schedule", "cron": "every day"}, {"type": "document_event"}, "daily"):
			r, token, _card = self.call(
				"save_routine", {"action": "schedule", "routine": self.mine, "trigger": trigger}, conv=conv
			)
			with self.subTest(trigger=trigger):
				self.assertFalse(r["ok"], r)
				self.assertIsNone(token)

	def test_delete_parks_a_card_and_confirm_deletes(self):
		conv = self.thread()
		r, token, card = self.call("save_routine", {"action": "delete", "routine": self.mine}, conv=conv)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertTrue(frappe.db.exists(ROUTINE, self.mine))
		self.assertEqual(card["headline"], "Delete routine Daily sales summary")
		self.assertTrue(self.confirm(token)["ok"])
		self.assertFalse(frappe.db.exists(ROUTINE, self.mine))

	def test_a_routine_changed_after_the_card_is_not_touched(self):
		conv = self.thread()
		_r, token, _card = self.call("save_routine", {"action": "on", "routine": self.mine}, conv=conv)
		frappe.db.set_value(ROUTINE, self.mine, "title", "Renamed later")
		done = self.confirm(token)
		self.assertIn("changed after the card", json.dumps(done))
		self.assertEqual(self.enabled(), 0, "the confirm of a stale card changes nothing")

	def test_the_carded_actions_are_in_the_brake_and_never_run_uncarded(self):
		self.assertIn("save_routine", api._BRAKE)
		conv = self.thread()
		frappe.db.set_value("Jarvis Conversation", conv, "auto_mode", 1)
		r, token, _card = self.call("save_routine", {"action": "on", "routine": self.mine}, conv=conv)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertEqual(self.enabled(), 0)
		# the body itself refuses an agent session: it runs only from the confirm
		with _as(OWNER), self.assertRaises(PermissionDeniedError):
			builder.save_routine(action="on", routine=self.mine, agent=self.agent.name, seen="x")


class TestWhoMay(SelfRoutineCase):
	def test_a_shared_person_runs_their_own_and_cannot_touch_the_owners(self):
		theirs = self.routine(OTHER, "My copy")
		conv = self.thread(OTHER)
		r, _t, _c = self.call("propose_routine", {"action": "list"}, user=OTHER, conv=conv)
		yours = {e["title"]: e["yours"] for e in r["data"]["routines"]}
		self.assertEqual(yours, {"My copy": True, "Daily sales summary": False})
		for action in ("run", "off", "on", "delete"):
			r, token, _c = self.call(
				"save_routine", {"action": action, "routine": self.mine}, user=OTHER, conv=conv
			)
			with self.subTest(action=action):
				self.assertFalse(r["ok"], r)
				self.assertIsNone(token)
				self.assertIn("belongs to my owner", r["error"]["message"])
		self.assertEqual(self.runs(), [])
		r, _t, _c = self.call("save_routine", {"action": "run", "routine": theirs}, user=OTHER, conv=conv)
		self.assertTrue(r["ok"], r)
		self.assertEqual(self.runs(theirs)[0].run_user, OTHER)

	def test_the_owner_cannot_touch_a_shared_persons_routine(self):
		theirs = self.routine(OTHER, "My copy")
		conv = self.thread()
		r, token, _c = self.call("save_routine", {"action": "run", "routine": theirs}, conv=conv)
		self.assertFalse(r["ok"])
		self.assertIn("no routine of yours", r["error"]["message"])
		self.assertEqual(self.runs(theirs), [])

	def test_a_person_no_longer_shared_is_refused(self):
		conv = self.thread(OTHER)
		theirs = self.routine(OTHER, "My copy")
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.agent.name)
			doc.visibility = "Private"
			doc.set("access", [])
			doc.save()
		r, token, _c = self.call("save_routine", {"action": "run", "routine": theirs}, user=OTHER, conv=conv)
		self.assertFalse(r["ok"])
		self.assertIsNone(token)
		self.assertEqual(self.runs(theirs), [])

	def test_another_agents_routine_is_not_found(self):
		other_agent = self.level_agent(CHANGE, agent_name="Second agent")
		elsewhere = self.routine(OWNER, "Elsewhere", agent=other_agent.name)
		conv = self.thread()
		for args in ({"action": "run", "routine": elsewhere}, {"action": "on", "routine": "Elsewhere"}):
			r, token, _c = self.call("save_routine", args, conv=conv)
			with self.subTest(args=args):
				self.assertFalse(r["ok"])
				self.assertIsNone(token)
		self.assertEqual(self.runs(elsewhere), [])

	def test_telegram_a_routine_run_a_scheduled_turn_and_the_main_chat_are_refused(self):
		# Telegram (owner, 2026-12-02 "anything can be done via chat also"): a linked person's own
		# Telegram chat now has the web chat's rules (test_agents_telegram_self); the rest below
		# stays refused.
		with patch("jarvis.agents.channels.link_refusal", return_value=None):
			key = TELEGRAM_KEY.format(self.agent.agent_id)
			self.assertIsNone(user_agents.tool_refusal(key, OWNER, "save_routine"))
			_agent_run_ctx.set_session_key(key)
			with _as(OWNER):
				self.assertTrue(self_routines.no_card({"action": "run", "routine": self.mine}))
				self.assertEqual(self_routines.chat_scope()[1], OWNER)
		# a routine run
		_agent_run_ctx.clear_session_key()
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = self.agent.name
		with _as(OWNER), self.assertRaises(PermissionDeniedError):
			self_routines.change_now("run", self.mine)
		frappe.flags.in_agent_routine = None
		frappe.flags.agent_routine_agent = None
		# a scheduled agent turn: same key shape, its chat is marked agent_initiated
		conv = self.thread(agent_initiated=True)
		for action in ("run", "off", "on"):
			r, token, _c = self.call("save_routine", {"action": action, "routine": self.mine}, conv=conv)
			with self.subTest(action=action):
				self.assertFalse(r["ok"], r)
				self.assertIsNone(token)
		# the main chat (no agent session)
		_agent_run_ctx.clear_session_key()
		r, token, _c = self.call("save_routine", {"action": "run", "routine": self.mine})
		self.assertFalse(r["ok"], r)
		self.assertIsNone(token)
		self.assertEqual(self.runs(), [])

	def test_the_main_chat_refusal_says_how_to_add_a_routine_from_there(self):
		# Break: the main chat's list call gets the agent-chat sentence, which a builder read as
		# "no routine work from here" and stopped (e2e 2026-12-06) although a routine is built there.
		_agent_run_ctx.clear_session_key()
		with _as(OWNER), self.assertRaises(PermissionDeniedError) as caught:
			builder.propose_routine(action="list")
		# Each action names its own main-chat route (live 2026-12-07); a list names propose_agent.
		self.assertEqual(str(caught.exception), self_routines.MAIN_LIST)
		self.assertIn("propose_agent with no details", self_routines.MAIN_LIST)
		self.assertIn("save_routine with no action", self_routines.MAIN_CHAT)

	def test_the_main_chat_refusal_envelope_is_a_redirect_without_an_admin_hint(self):
		# Break: kind not_fixable plus "ask your administrator" contradicted the how-to sentence.
		_agent_run_ctx.clear_session_key()
		with _as(OWNER):
			result = api._dispatch_and_wrap("propose_routine", {"action": "list"}, False)
		error = result["error"]
		self.assertEqual(error["message"], self_routines.MAIN_LIST)
		self.assertEqual(error["kind"], "fixable")
		self.assertNotIn("administrator", error.get("hint", "").lower())
		self.assertEqual(error.get("hint", ""), "")

	def test_other_permission_refusals_keep_their_kind_and_hint(self):
		_agent_run_ctx.clear_session_key()
		with (
			_as(OWNER),
			patch.object(self_routines, "person_scope", side_effect=PermissionDeniedError("nope")),
		):
			result = api._dispatch_and_wrap("propose_routine", {"action": "list"}, False)
		self.assertEqual(result["error"]["kind"], "not_fixable")
		self.assertIn("administrator", result["error"]["hint"])

	def test_an_unknown_action_is_refused(self):
		conv = self.thread()
		r, token, _c = self.call("save_routine", {"action": "approve", "routine": self.mine}, conv=conv)
		self.assertFalse(r["ok"])
		self.assertIsNone(token)


class TestPersonaSaysDoItYourself(SelfRoutineCase):
	def test_the_environment_and_the_do_it_yourself_rule_and_no_panel_for_routines(self):
		with SiteOffers():
			text = framework_of(stand_in(telegram_enabled=1, computer=1))
		for part in (
			"a Jarvis agent working in this company's ERP with the rights of the person chatting",
			agent_persona.WHERE_TELEGRAM,
			agent_persona.ROUTINES_CAN,
			agent_persona.DO_IT,
			*[r["say"] for r in parity.rows(parity.PERSON) if r["say"]],
		):
			self.assertIn(part, text)
		for gone in ("Routines part", "starts switched off", "Agents page"):
			self.assertNotIn(gone, text)

	def test_the_only_the_person_list_follows_the_switches(self):
		with SiteOffers(connectors=False):
			text = framework_of(stand_in(routines_enabled=0, telegram_enabled=0, apps_enabled=0))
		owner_only = next(r["say"] for r in parity.rows(parity.PERSON) if r["key"] == "share_delete")
		self.assertIn(agent_persona.DO_IT + owner_only + ".", text)
		self.assertNotIn(agent_persona.ROUTINES_CAN, text)

	def test_the_tool_answers_never_send_the_person_to_the_agents_page(self):
		for text in (builder.GUIDE_RULES, builder.save_routine.__doc__ or ""):
			self.assertNotIn("Agents page", text)
		self.assertNotIn("Agents page", json.dumps(builder.routine_guide()))


class TestCardWhenWords(FrappeTestCase):
	"""L8: the card's "When" and "Now" rows say what the list says for a record event."""

	def test_a_record_event_names_the_record_and_the_event(self):
		row = frappe._dict(
			trigger_type="document_event",
			cron=None,
			timezone=None,
			event_doctype="ToDo",
			event="after_insert",
		)
		self.assertEqual(self_routines._when_row(row), "When a ToDo is created")
		self.assertEqual(
			self_routines._when_row(row),
			self_routines._when({"type": "document_event", "event_doctype": "ToDo", "event": "after_insert"}),
		)

	def test_a_row_without_its_record_keeps_the_generic_line(self):
		row = frappe._dict(trigger_type="document_event", cron=None, timezone=None)
		self.assertEqual(self_routines._when_row(row), "When a record changes")
