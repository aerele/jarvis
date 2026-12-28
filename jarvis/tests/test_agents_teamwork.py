"""Agents asking agents (teamwork, base design 6a): the app enforces every rule, not the skill text.

No model runs: the answering turn is a fake ``_enqueue_turn`` that, when a test wants an answer,
settles the answering chat the way the turn's finalize does.
"""

from __future__ import annotations

import json
import threading
import time
from unittest.mock import patch

import frappe

from jarvis.agents import base_skills, door, teamwork
from jarvis.chat import api as _chat_api
from jarvis.chat import turn_handler, user_agents
from jarvis.exceptions import InvalidArgumentError, PermissionDeniedError
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as
from jarvis.tools import _agent_run_ctx

REAL_ENQUEUE = _chat_api._enqueue_turn  # before any test patches it
ASK = "Jarvis Agent Ask"
CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
REAL_HOLD = teamwork.HOLD_SECONDS  # before TeamCase sets it to 0
# The longest one ask may keep the web worker of its tool request, with room for the steps
# around the hold (gates, the ask row, the queued turn).
HOLD_BUDGET_SECONDS = 10
NEEDS_READ = {"answer": "", "needs_read": True}
ONLY, ANY, NONE = (user_agents.TEAMMATES_ONLY, user_agents.TEAMMATES_ANY, user_agents.TEAMMATES_NONE)


class TeamCase(UserAgentCase):
	def setUp(self):
		# A test here commits (the ask commits before it queues the turn): a new snapshot, so the
		# next test does not meet a Singles row the last one changed (error 1020).
		frappe.db.rollback()
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self._start(patch.object(teamwork, "HOLD_SECONDS", 0))
		# No test reaches a model: the quick call is off unless a test turns it on, and its HTTP
		# door answers "needs a read" (the full turn) when it is on.
		self._start(patch.dict(frappe.conf, {teamwork.QUICK_SWITCH: 0}))
		self.model_calls = []
		self.quick_reply = NEEDS_READ
		self.pool = []  # the model list the fake agent server offers
		self.route = self._start(
			patch("jarvis.triggers.llm_task_client._call_route", side_effect=self._route)
		)
		self.deleted = []
		self._start(
			patch.object(
				teamwork, "_delete_runtime_session", side_effect=lambda key: self.deleted.append(key) or True
			)
		)
		self.answer = "320 in stock, 250 planned by 18 Dec."
		self.enqueue = self._start(patch("jarvis.chat.api._enqueue_turn", side_effect=self._turn))
		self.settle_with = self.answer  # None: the answer does not come in time
		frappe.db.delete(ASK)
		self.addCleanup(self._clean)

	def _route(self, path, body, read_timeout):
		"""The agent server's llm-task routes: the model list (empty), and the quick call, whose
		reply is ``quick_reply`` (a dict is the model's JSON; a callable is called; an exception is
		raised)."""
		from jarvis.chat import plugin_routes

		if path == plugin_routes.LLM_TASK_MODELS_PATH:
			return 200, json.dumps({"ok": True, "models": self.pool}).encode()
		self.model_calls.append({**body["args"], "read_timeout": read_timeout})
		reply = self.quick_reply
		if isinstance(reply, BaseException):
			raise reply
		if callable(reply):
			return reply()
		result = {"provider": "prov", "model": "m1", "json": reply}
		return 200, json.dumps({"ok": True, "result": {"details": result}}).encode()

	def _clean(self):
		frappe.set_user("Administrator")
		_agent_run_ctx.clear_session_key()
		frappe.db.delete(ASK)

	def _turn(self, conversation, prompt, **kw):
		"""The asked agent's turn: settle its chat with an answer, or leave it open."""
		if self.settle_with is not None:
			frappe.get_doc(
				{
					"doctype": MSG,
					"conversation": conversation,
					"seq": 1,
					"role": "assistant",
					"content": self.settle_with,
				}
			).insert(ignore_permissions=True)
			teamwork.settled(conversation, False, None)
		return {"run_id": "run-1"}

	def agents(self, mode=ONLY, listed=True, **asker):
		"""An asking agent (owner OWNER) and its teammate (owner OWNER, description set)."""
		self.mate = self.make_agent(agent_name="Manufacturing", description="Stock and production plans")
		values = {"teammates_mode": mode, **asker}
		if listed:
			values["teammates_json"] = json.dumps([self.mate.name])
		self.asker = self.make_agent(agent_name="Sales", **values)
		for row in (self.mate, self.asker):
			keys = [door.budget_key(row.name, u) for u in (OWNER, OTHER)]
			frappe.cache.delete(*keys)
			self.addCleanup(frappe.cache.delete, *keys)

	def chat_of(self, agent, user=OWNER):
		"""A person's own chat with ``agent`` and its session key."""
		with _as(user):
			conversation = user_agents.open_conversation(frappe._dict(agent))
		return conversation, frappe.db.get_value(CONV, conversation, "session_key")

	def ask(self, agent_ref=None, question="Stock of Widget A by 20 Dec?", *, user=OWNER, key=None):
		conversation, own_key = self.chat_of(self.asker, user)
		self.asking_chat = conversation
		frappe.set_user(user)
		_agent_run_ctx.set_session_key(key or own_key)
		return teamwork.ask_agent(agent_ref or self.mate.name, question)

	def lines(self, conversation):
		return frappe.get_all(
			MSG,
			filters={"conversation": conversation, "ref_doctype": ASK},
			fields=["content", "ref_name"],
			order_by="seq",
		)


class TestAskAgent(TeamCase):
	def test_a_listed_teammate_answers_and_the_answer_comes_back(self):
		"""The whole path: gates, a one-turn chat for the asked agent as the same person, its answer."""
		self.agents()
		out = self.ask()
		self.assertEqual(out["answer"], self.answer)
		self.assertEqual(out["answered_by"], "Manufacturing")
		ask = frappe.get_doc(ASK, {"asked_agent": self.mate.name})
		self.assertEqual((ask.person, ask.asker_agent, ask.status), (OWNER, self.asker.name, "Answered"))
		self.assertEqual(frappe.db.get_value(CONV, ask.asked_conversation, "user_agent"), self.mate.agent_id)
		self.assertEqual(door.runs_today(self.mate.name, OWNER), 1, "the ask counts as a normal turn")

	def test_the_person_sees_who_was_asked_what_and_the_answer(self):
		"""A hidden ask is the break: the asking chat gets a line naming the agent and the question,
		then one naming the agent that answered, even when the answer came back inside the tool call."""
		self.agents()
		self.ask()
		lines = [m.content for m in self.lines(self.asking_chat)]
		self.assertEqual(
			lines,
			[
				"Asking Manufacturing: Stock of Widget A by 20 Dec?",
				f"Manufacturing answered: {self.answer}",
			],
		)

	def test_a_late_answer_lands_once_in_the_asking_chat_with_a_note_for_the_agent(self):
		self.agents()
		self.settle_with = None
		out = self.ask()
		self.assertIn("has not answered yet", out["note"])
		ask = frappe.get_doc(ASK, {"asked_agent": self.mate.name})
		self.assertEqual(ask.waiter_gone, 1)
		frappe.get_doc(
			{
				"doctype": MSG,
				"conversation": ask.asked_conversation,
				"seq": 1,
				"role": "assistant",
				"content": "Late answer.",
			}
		).insert(ignore_permissions=True)
		teamwork.settled(ask.asked_conversation, False, None)
		teamwork.settled(ask.asked_conversation, False, None)  # a repeated finalize must not post twice
		answers = [m for m in self.lines(self.asking_chat) if m.ref_name.endswith(":answer")]
		self.assertEqual([m.content for m in answers], ["Manufacturing answered: Late answer."])
		notes = frappe.db.get_value(CONV, self.asking_chat, "pending_agent_notes")
		self.assertIn("Late answer.", notes)

	def test_an_errored_answer_is_a_failed_ask_not_an_answer(self):
		self.agents()
		self.settle_with = None
		self.ask()
		ask = frappe.get_doc(ASK, {"asked_agent": self.mate.name})
		teamwork.settled(ask.asked_conversation, True, None)
		self.assertEqual(frappe.db.get_value(ASK, ask.name, "status"), "Failed")
		self.assertTrue([m for m in self.lines(self.asking_chat) if m.ref_name.endswith(":failed")])

	def test_with_no_agent_it_lists_who_may_be_asked_with_a_good_at_line(self):
		self.agents()
		other = self.make_agent(agent_name="Finance", description="Cash and payments")
		conversation, key = self.chat_of(self.asker)
		frappe.set_user(OWNER)
		_agent_run_ctx.set_session_key(key)
		listed = teamwork.ask_agent()["agents"]
		self.assertEqual(
			[(a["name"], a["good_at"]) for a in listed], [("Manufacturing", "Stock and production plans")]
		)
		self.assertNotIn(other.name, [a["agent"] for a in listed], "Only these: unlisted agents stay out")

	def test_any_mode_reaches_the_owners_own_agents_never_another_owners_even_when_shared(self):
		"""Trust boundary (HR-8): another owner's agent writes its own brief and answers, so its text
		must never reach this agent's model, shared with the person or not."""
		self.agents(mode=ANY, listed=False)
		private = self.make_agent(OTHER, agent_name="Hidden")
		shared = self.make_agent(
			OTHER,
			agent_name="Shared one",
			visibility="Shared",
			access=[{"principal_type": "User", "principal": OWNER}],
		)
		_c, key = self.chat_of(self.asker)
		frappe.set_user(OWNER)
		_agent_run_ctx.set_session_key(key)
		names = {a["agent"] for a in teamwork.ask_agent()["agents"]}
		self.assertEqual(names, {self.mate.name})
		for other in (private, shared):
			with self.assertRaises(PermissionDeniedError):
				teamwork.ask_agent(other.name, "Hello?")
		self.enqueue.assert_not_called()

	def test_an_agent_with_a_shell_or_browser_is_not_askable(self):
		"""The answering turn runs on the runtime, where a shell or a browser acts without passing
		the app's read only gate, so such an agent is never asked."""
		self.agents()
		for field in ("allow_shell", "allow_browser"):
			with self.subTest(field=field):
				frappe.db.set_value(DOCTYPE, self.mate.name, field, 1)
				with self.assertRaises(PermissionDeniedError):
					self.ask()
				frappe.db.set_value(DOCTYPE, self.mate.name, field, 0)
		self.enqueue.assert_not_called()

	def test_goal_tools_are_askable_but_a_shell_browser_or_unknown_native_tool_still_blocks(self):
		"""The goal tools no longer block (the answering session is deleted after the answer), but any
		other native name still does: the gate stays closed for what is not known as a read."""
		self.agents()
		goal = ["get_goal", "create_goal", "update_goal"]
		for native in (goal + ["browser"], goal + ["exec"], ["get_goal", "mystery"]):
			with self.subTest(native=native), patch.object(teamwork, "native_tools", return_value=native):
				with self.assertRaises(PermissionDeniedError):
					self.ask()
		with patch.object(teamwork, "native_tools", return_value=goal + ["web_fetch", "read"]):
			self.assertEqual(self.ask()["answered_by"], "Manufacturing")

	def test_the_answering_session_is_dropped_after_the_answer_is_recorded(self):
		"""A goal made in the answering session must not outlive the answer: the delete runs on that
		chat's own key, and only once the answer row says Answered."""
		self.agents()
		seen = []
		real = teamwork._delete_runtime_session.side_effect

		def check(key):
			seen.append(frappe.db.get_value(ASK, {"asked_agent": self.mate.name}, "status"))
			return real(key)

		teamwork._delete_runtime_session.side_effect = check
		self.ask()
		ask = frappe.get_doc(ASK, {"asked_agent": self.mate.name})
		key = frappe.db.get_value(CONV, ask.asked_conversation, "session_key")
		self.assertEqual(self.deleted, [key])
		self.assertEqual(seen, ["Answered"])
		self.assertFalse(frappe.db.exists("Jarvis Chat Session", {"session_key": key}))

	def test_a_drop_that_fails_keeps_the_session_row_for_the_sweep_to_retry(self):
		self.agents()
		teamwork._delete_runtime_session.side_effect = lambda key: False
		self.ask()
		ask = frappe.get_doc(ASK, {"asked_agent": self.mate.name})
		key = frappe.db.get_value(CONV, ask.asked_conversation, "session_key")
		self.assertTrue(frappe.db.exists("Jarvis Chat Session", {"session_key": key}))
		teamwork._delete_runtime_session.side_effect = lambda key: self.deleted.append(key) or True
		teamwork.sweep()
		self.assertIn(key, self.deleted)
		self.assertFalse(frappe.db.exists("Jarvis Chat Session", {"session_key": key}))

	def test_the_sweep_drops_the_session_of_an_ask_that_timed_out(self):
		self.agents()
		self.settle_with = None
		self.ask()
		ask = frappe.get_doc(ASK, {"asked_agent": self.mate.name})
		key = frappe.db.get_value(CONV, ask.asked_conversation, "session_key")
		frappe.db.set_value(
			ASK,
			ask.name,
			"creation",
			frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-1),
			update_modified=False,
		)
		teamwork.sweep()
		self.assertEqual(frappe.db.get_value(ASK, ask.name, "status"), "Failed")
		self.assertIn(key, self.deleted)

	def test_nothing_can_be_sent_into_an_answering_chat(self):
		"""The answering chat is closed once answered: a typed message, a steer or a retry is refused
		at the app, so the dropped session is never re-created."""
		from jarvis.chat import api as chat_api

		self.agents()
		self.ask()
		ask = frappe.get_doc(ASK, {"asked_agent": self.mate.name})
		with _as(OWNER):
			conv = frappe.get_doc(CONV, ask.asked_conversation)
			with self.assertRaises(frappe.ValidationError):
				chat_api._reject_send_into_armed_conversation(conv)
			self.enqueue.reset_mock()
			out = None
			try:
				out = chat_api.send_message(ask.asked_conversation, "one more thing")
			except frappe.ValidationError:
				pass
			self.assertFalse(out and out.get("ok"))
			self.enqueue.assert_not_called()

	def test_no_other_producer_can_start_a_turn_in_an_answering_chat(self):
		"""A macro step, continuation or retry reaches ``_enqueue_turn``, not ``send_message``: it
		refuses an answering chat unless teamwork passes ``answering=True``."""
		self.agents()
		self.settle_with = None
		self.ask()
		ask = frappe.get_doc(ASK, {"asked_agent": self.mate.name})
		with patch("jarvis.chat.api._dispatch_turn") as dispatch:
			out = REAL_ENQUEUE(ask.asked_conversation, "go on", origin="macro")
		self.assertEqual(out, {"ok": False, "reason": "answering_chat_closed"})
		dispatch.assert_not_called()

	def test_a_teammate_with_can_be_asked_off_refuses(self):
		self.agents()
		frappe.db.set_value(DOCTYPE, self.mate.name, "can_be_asked", 0)
		with self.assertRaises(PermissionDeniedError):
			self.ask()
		self.assertFalse(frappe.db.exists(ASK, {"asked_agent": self.mate.name}))

	def test_mode_none_refuses_every_ask(self):
		self.agents(mode=NONE)
		with self.assertRaises(PermissionDeniedError) as raised:
			self.ask()
		self.assertIn("may not ask other agents", str(raised.exception))
		self.enqueue.assert_not_called()

	def test_an_agent_not_in_the_list_is_refused_with_the_same_sentence_as_a_missing_one(self):
		self.agents()
		outsider = self.make_agent(agent_name="Finance")
		for ref in (outsider.name, "no-such-agent"):
			with self.assertRaises(PermissionDeniedError) as raised:
				self.ask(ref)
			self.assertEqual(str(raised.exception), teamwork.NOT_ALLOWED)

	def test_an_agent_cannot_ask_itself(self):
		self.agents(mode=ANY, listed=False)
		with self.assertRaises(PermissionDeniedError):
			self.ask(self.asker.name)

	def test_a_draft_teammate_is_not_askable(self):
		self.agents()
		frappe.db.set_value(DOCTYPE, self.mate.name, "is_draft", 1)
		with self.assertRaises(PermissionDeniedError):
			self.ask()

	def test_a_question_is_needed(self):
		self.agents()
		with self.assertRaises(InvalidArgumentError):
			self.ask(question="  ")

	def test_a_used_up_budget_of_the_asked_agent_refuses_and_leaves_no_rows(self):
		self.agents()
		with patch.object(door, "_max_runs", return_value=0), self.assertRaises(PermissionDeniedError):
			self.ask()
		self.assertFalse(frappe.db.exists(ASK, {"asked_agent": self.mate.name}))
		self.enqueue.assert_not_called()

	def test_a_site_with_no_room_returns_a_note_and_gives_the_run_back(self):
		self.agents()
		self.enqueue.side_effect = lambda *a, **k: {"ok": False, "overloaded": True}
		out = self.ask()
		self.assertEqual(out["note"], teamwork.BUSY)
		self.assertFalse(frappe.db.exists(ASK, {"asked_agent": self.mate.name}))
		self.assertEqual(door.runs_today(self.mate.name, OWNER), 0)

	def test_the_answering_turn_waits_in_the_background_line_behind_typed_chat(self):
		"""The break: an agent's ask jumping ahead of a person's typed message (E3). The answering
		turn is still the one turn that chat may take."""
		self.agents()
		self.ask()
		kwargs = self.enqueue.call_args.kwargs
		self.assertEqual((kwargs["interactive"], kwargs["answering"]), (False, True))

	def test_a_routine_run_cannot_ask(self):
		self.agents()
		with patch.dict(
			frappe.local.flags, {"in_agent_routine": True, "agent_routine_agent": self.asker.name}
		):
			with self.assertRaises(PermissionDeniedError):
				self.ask()

	def test_the_main_chat_cannot_ask(self):
		self.agents()
		frappe.set_user(OWNER)
		_agent_run_ctx.set_session_key(None)
		with self.assertRaises(PermissionDeniedError):
			teamwork.ask_agent(self.mate.name, "Hello?")


PINNED_ANSWER_TOOLS = (
	"compute describe_customizations find_skills get_balance_on get_bank_recon_inputs get_comments "
	"get_creation_context get_customer_outstanding get_doc get_employee_shift get_engagement_config "
	"get_exchange_rate get_file_pages get_fiscal_year get_gstr1_summary get_holidays_for_employee "
	"get_itemised_tax_breakup get_leave_balance_on get_leave_details get_leaves_for_period "
	"get_linked_docs get_list get_my_access get_naming_series_preview get_party_dashboard_info "
	"get_report_filters get_schema get_skill get_stock_balance get_submitted_linked_docs "
	"get_valuation_rate get_workflow_transitions list_connector_actions preview_doc preview_import "
	"preview_landed_cost_voucher query query_file query_report read_file read_wiki recall "
	"resolve_links run_report scan_barcode summarize_dataset validate_script"
).split()


class TestAnsweringChat(TeamCase):
	"""The chat an asked agent answers in: read only, and one hop."""

	def answering(self):
		self.agents()
		self.settle_with = None
		self.ask()
		ask = frappe.get_doc(ASK, {"asked_agent": self.mate.name})
		return ask, frappe.db.get_value(CONV, ask.asked_conversation, "session_key")

	def refusal(self, key, tool):
		return user_agents.tool_refusal(key, OWNER, tool)

	def test_it_may_read_but_never_change_anything(self):
		self.agents(tools_json=None)
		frappe.db.set_value(
			DOCTYPE, self.mate.name, "tools_json", json.dumps(["get_list", "create_doc", "send_email"])
		)
		self.settle_with = None
		self.ask()
		key = frappe.db.get_value(
			CONV, frappe.get_doc(ASK, {"asked_agent": self.mate.name}).asked_conversation, "session_key"
		)
		self.assertIsNone(self.refusal(key, "get_list"))
		for tool in (
			"create_doc",
			"send_email",
			"export_excel",
			"my_settings",
			"save_routine",
			"remember",
			"computer_shell",
		):
			with self.subTest(tool=tool):
				self.assertEqual(self.refusal(key, tool), teamwork.READ_ONLY)

	def test_the_answering_tool_set_is_pinned_and_every_other_registry_tool_is_refused(self):
		"""A new tool must be read and added by hand: until then an answering chat refuses it."""
		from jarvis.tools.registry import list_tools

		self.assertEqual(sorted(teamwork.ANSWER_ALLOWED), sorted(PINNED_ANSWER_TOOLS))
		_ask, key = self.answering()
		for tool in list_tools():
			with self.subTest(tool=tool):
				got = self.refusal(key, tool)
				if tool in PINNED_ANSWER_TOOLS:  # past this gate; the agent's own tool list decides next
					self.assertNotEqual(got, teamwork.READ_ONLY)
				else:
					self.assertEqual(got, teamwork.READ_ONLY)
		for tool in (
			"run_method",
			"export_query",
			"report_pdf",
			"download_vcard",
			"try_routine",
			"schedule_run",
			"record_agent_run",
			"stage_ticket_triage_proposals",
			"share_doc",
			"add_tag",
			"assign_to",
			"follow_document",
		):
			self.assertEqual(self.refusal(key, tool), teamwork.READ_ONLY, tool)

	def test_the_answering_chat_is_a_web_chat_hidden_from_the_list_and_untitled_by_effects(self):
		"""Not a Telegram key, not in the person's sidebar or palette, and finalize adds no title,
		suggestions or nudge to it."""
		ask, key = self.answering()
		self.assertTrue(user_agents.DASHBOARD_RE.fullmatch(key))
		self.assertFalse(key.startswith(f"agent:{self.mate.agent_id}:telegram"))
		from jarvis.chat import api as chat_api

		frappe.set_user(OWNER)
		self.assertNotIn(
			ask.asked_conversation,
			[r["name"] for r in chat_api.list_conversations(refresh=1, include_agent_threads=1)],
		)
		self.assertNotIn(ask.asked_conversation, [r["name"] for r in chat_api.search_conversations()["rows"]])
		self.assertTrue(teamwork.is_answering(ask.asked_conversation))

	def test_recall_in_an_answering_chat_reads_the_asking_persons_memory_only(self):
		"""Shared-person leakage: the memory is keyed by (agent, person); never the owner's."""
		from jarvis.agents import memory
		from jarvis.tools import _agent_memory

		self.agents()
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.mate.name)
			doc.visibility = "Shared"
			doc.set("access", [{"principal_type": "User", "principal": OTHER}])
			doc.save()
		memory.write(self.mate.name, OWNER, "owner secret", memory.EMPTY_VERSION)
		memory.write(self.mate.name, OTHER, "other fact", memory.EMPTY_VERSION)
		frappe.db.set_value(DOCTYPE, self.mate.name, "memory_enabled", 1)
		_c, key = self.chat_of(self.mate, OTHER)
		frappe.set_user(OTHER)
		_agent_run_ctx.set_session_key(key)
		self.assertEqual(_agent_memory.recall_for()["content"], "other fact")

	def test_an_ask_is_readable_by_the_asker_and_the_owner_only_and_goes_with_the_agent(self):
		self.agents()
		self.ask()
		ask = frappe.get_doc(ASK, {"asked_agent": self.mate.name})
		third = "ua-third@example.com"
		from jarvis.tests.test_part3_security import _ensure_user

		# Made as an administrator: ``ask`` left the owner as the session user, who may not edit users.
		with _as("Administrator"):
			_ensure_user(third, ["Jarvis User"])
		self.assertTrue(teamwork.has_ask_permission(ask, "read", OWNER))
		self.assertFalse(teamwork.has_ask_permission(ask, "read", OTHER))
		self.assertFalse(teamwork.has_ask_permission(ask, "write", OWNER))
		self.assertIn(OWNER, teamwork.ask_query_conditions(OWNER))
		self.assertEqual(frappe.get_list(ASK, user=OTHER, pluck="name"), [])
		self.assertIn(ask.name, frappe.get_list(ASK, user=OWNER, pluck="name"))
		# A shared person's ask is theirs: the agent's owner cannot read it.
		theirs = frappe.get_doc(
			{
				"doctype": ASK,
				"person": OTHER,
				"asker_agent": self.asker.name,
				"asked_agent": self.mate.name,
				"question": "q",
			}
		).insert(ignore_permissions=True)
		self.assertFalse(teamwork.has_ask_permission(theirs, "read", OWNER))
		self.assertTrue(teamwork.has_ask_permission(theirs, "read", OTHER))
		self.assertNotIn(theirs.name, frappe.get_list(ASK, user=OWNER, pluck="name"))
		self.assertIn(theirs.name, frappe.get_list(ASK, user=OTHER, pluck="name"))
		teamwork.delete_for_agent(self.mate.name)
		self.assertFalse(frappe.db.exists(ASK, ask.name))

	def test_the_read_only_gate_survives_deleting_the_ask_row_and_the_agent_clean_up(self):
		"""Fail open if the gate hung on the ask row: the marker is on the chat itself."""
		ask, key = self.answering()
		chat = ask.asked_conversation
		self.assertEqual(frappe.db.get_value(CONV, chat, "answering_ask"), ask.name)
		frappe.delete_doc(ASK, ask.name, ignore_permissions=True, force=True)
		self.assertEqual(self.refusal(key, "create_doc"), teamwork.READ_ONLY)
		self.assertEqual(self.refusal(key, "ask_agent"), teamwork.READ_ONLY)
		self.assertTrue(teamwork.is_answering(chat))

	def test_deleting_the_agent_closes_the_answering_chat_and_drops_its_session(self):
		ask, key = self.answering()
		teamwork.delete_for_agent(self.mate.name)
		self.assertEqual(frappe.db.get_value(CONV, ask.asked_conversation, "status"), "Archived")
		self.assertFalse(frappe.db.exists("Jarvis Chat Session", {"session_key": key}))
		self.assertEqual(self.refusal(key, "create_doc"), teamwork.READ_ONLY)

	def test_the_gate_is_on_the_chat_so_a_new_key_of_it_stays_read_only(self):
		"""A re-minted session key moves to the same chat; a marker on the key would be lost."""
		ask, _key = self.answering()
		with _as(OWNER):
			fresh = user_agents.mint_session(self.mate.agent_id, OWNER)
		frappe.db.set_value(CONV, ask.asked_conversation, "session_key", fresh)
		self.assertEqual(self.refusal(fresh, "create_doc"), teamwork.READ_ONLY)

	def test_it_cannot_ask_onward(self):
		ask, key = self.answering()
		self.assertEqual(self.refusal(key, "ask_agent"), teamwork.READ_ONLY)
		frappe.set_user(OWNER)
		_agent_run_ctx.set_session_key(key)
		with self.assertRaises(PermissionDeniedError) as raised:
			teamwork.ask_agent(self.asker.name, "And you?")
		self.assertIn(str(raised.exception), (teamwork.ONE_HOP, teamwork.NOT_HERE))

	def test_an_ordinary_chat_of_the_same_agent_is_not_read_only(self):
		"""The gate must not leak: the asked agent's own thread keeps its tools."""
		self.agents()
		frappe.db.set_value(DOCTYPE, self.mate.name, "tools_json", json.dumps(["get_list", "create_doc"]))
		_c, key = self.chat_of(self.mate)
		self.assertIsNone(self.refusal(key, "create_doc"))


class TestOpenByDefault(TeamCase):
	def test_an_agent_with_no_teammates_setting_may_ask_its_owners_agents_only(self):
		"""The break: two agents that cannot ask each other until the owner edits settings."""
		self.agents(listed=False)
		frappe.db.set_value(DOCTYPE, self.asker.name, "teammates_mode", None)
		theirs = self.make_agent(
			OTHER,
			agent_name="Not yours",
			visibility="Shared",
			access=[{"principal_type": "User", "principal": OWNER}],
		)
		row = frappe.db.get_value(DOCTYPE, self.asker.name, "*", as_dict=True)
		names = [e["agent"] for e in teamwork.directory(row, OWNER)]
		self.assertEqual(names, [self.mate.name])
		self.assertNotIn(theirs.name, names)

	def test_the_patch_opens_an_untouched_agent_and_keeps_a_made_list(self):
		"""The break: old agents staying closed (or closed on the runtime), or a narrowed one opened."""
		from jarvis.patches import v2_41_teammates_open_by_default as patch_module

		self.agents()
		untouched = self.make_agent(agent_name="Untouched", teammates_mode=ONLY)
		patch_module.execute()

		def state(name):
			return frappe.db.get_value(DOCTYPE, name, ["teammates_mode", "sync_status"])

		self.assertEqual(state(untouched.name), (ANY, "Pending"))
		self.assertEqual(state(self.asker.name), (ONLY, "Synced"))
		self.sync.assert_called()

	def test_list_teammates_answers_the_directory_and_refuses_a_stranger(self):
		"""The break: the @ menu naming another person's agents to someone who may not use the agent."""
		from jarvis.agents.api_agents import list_teammates

		self.agents()
		with _as(OWNER):
			out = list_teammates(self.asker.name)["data"]["agents"]
		self.assertEqual([(e["agent"], e["name"]) for e in out], [(self.mate.name, "Manufacturing")])
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			list_teammates(self.asker.name)


class TestTeamworkTool(TeamCase):
	def test_ask_agent_is_given_only_while_someone_may_be_asked(self):
		self.agents()
		self.assertIn("ask_agent", user_agents.effective_tools(self.asker))
		with_none = {**self.asker, "teammates_mode": NONE}
		self.assertNotIn("ask_agent", user_agents.effective_tools(frappe._dict(with_none)))
		empty = {**self.asker, "teammates_json": None}
		self.assertNotIn("ask_agent", user_agents.effective_tools(frappe._dict(empty)))
		anyone = {**empty, "teammates_mode": ANY}
		self.assertIn("ask_agent", user_agents.effective_tools(frappe._dict(anyone)))

	def test_ask_agent_is_hidden_when_no_teammate_is_askable(self):
		self.agents()
		self.assertIn("ask_agent", user_agents.effective_tools(self.asker))
		with patch.object(teamwork, "native_tools", return_value=["exec"]):
			self.assertNotIn("ask_agent", user_agents.effective_tools(self.asker))

	def test_two_agents_that_list_each_other_do_not_recurse(self):
		self.agents()
		frappe.db.set_value(DOCTYPE, self.mate.name, {"teammates_mode": ANY})
		self.assertIn(
			"ask_agent", user_agents.effective_tools(frappe.get_cached_doc(DOCTYPE, self.mate.name))
		)

	def test_the_teamwork_skill_ships_with_the_tool_and_not_without_it(self):
		self.agents()

		def slugs(row):
			return {f["slug"] for f in base_skills.for_tools(user_agents.effective_tools(frappe._dict(row)))}

		self.assertIn("base-teamwork", slugs(self.asker))
		self.assertNotIn("base-teamwork", slugs({**self.asker, "teammates_mode": NONE}))

	def test_a_teammate_another_person_owns_is_refused_on_save(self):
		self.agents()
		private = self.make_agent(
			OTHER,
			agent_name="Not yours",
			visibility="Shared",
			access=[{"principal_type": "User", "principal": OWNER}],
		)
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.asker.name)
			doc.teammates_json = json.dumps([private.name])
			with self.assertRaises(frappe.ValidationError):
				doc.save()

	def test_the_teammates_setting_is_saved_clean_and_marks_the_agent_for_sync(self):
		"""Adding a teammate changes what the agent gets (the tool), so the runtime is pushed again."""
		self.agents(listed=False)
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, self.asker.name)
			doc.teammates_json = json.dumps([self.mate.name, self.mate.name])
			doc.save()
		self.assertEqual(
			json.loads(frappe.db.get_value(DOCTYPE, self.asker.name, "teammates_json")), [self.mate.name]
		)
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.asker.name, "sync_status"), "Pending")

	def test_switching_can_be_asked_pushes_the_set_so_the_other_agents_get_or_lose_the_tool(self):
		"""With "Any agent I can use" nobody saves the asking agent when a teammate appears or goes."""
		from unittest.mock import patch

		self.agents()
		with _as(OWNER), patch("jarvis.chat.user_agent_sync.request_sync") as push:
			doc = frappe.get_doc(DOCTYPE, self.mate.name)
			doc.can_be_asked = 0
			doc.save()
		self.assertEqual(push.call_count, 1)

	def test_a_telegram_chat_cannot_ask(self):
		self.agents()
		key = f"agent:{self.asker.agent_id}:telegram:direct:42"
		self.assertEqual(user_agents.tool_refusal(key, OWNER, "ask_agent"), teamwork.NOT_HERE)


class TestMention(TeamCase):
	"""@ in an agent thread: the turn must say what it means, or the model only nods."""

	def test_the_longest_teammate_name_wins_and_nothing_else_matches(self):
		short = {"agent": "a1", "name": "Stock Alerts SM"}
		long = {"agent": "a2", "name": "Stock Alerts SM3"}
		team = [short, long]
		self.assertEqual(teamwork.mentioned("@stock alerts sm3 hello", team), [long])
		self.assertEqual(teamwork.mentioned("Ask @Stock Alerts SM, then tell me", team), [short])
		self.assertEqual(teamwork.mentioned("@Stock Alerts SM and @Stock Alerts SM3", team), team)
		self.assertEqual(teamwork.mentioned("@Stock Alerts SMS and @Finance", team), [])
		self.assertEqual(teamwork.mentioned("mail bob@Stock Alerts SM", team), [], "an address")

	def turn(self, conversation: str, text: str) -> str:
		"""The prompt of a message OWNER typed in ``conversation``."""
		msg = frappe.get_doc(
			{
				"doctype": MSG,
				"conversation": conversation,
				"seq": 1,
				"role": "user",
				"content": text,
			}
		).insert(ignore_permissions=True)
		# Only the server may stamp the origin of a row.
		frappe.db.set_value(MSG, msg.name, {"owner": OWNER, "origin": "human"}, update_modified=False)
		# The runtime contract check needs a synced connection, which a test site may not have.
		with patch.object(turn_handler, "get_profile"):
			return turn_handler.assemble_prompt(
				frappe.get_doc(CONV, conversation),
				message_id=msg.name,
				conversation_id=conversation,
				context={},
				attachments=[],
				user=OWNER,
			).user_message

	def test_a_mention_reaches_the_turn_of_an_agent_thread_only(self):
		self.agents()
		conversation, _key = self.chat_of(self.asker)
		prompt = self.turn(conversation, "@Manufacturing what are you good at?")
		self.assertIn(f'"Manufacturing" (agent: "{self.mate.name}")', prompt)
		self.assertIn("ask_agent", prompt)

		main = frappe.get_doc({"doctype": CONV, "title": "main"}).insert(ignore_permissions=True)
		self.assertNotIn("ask_agent", self.turn(main.name, "@Manufacturing hello"))
		# A main chat pays nothing: not even the agent row is read.
		with patch.object(frappe.db, "get_value") as read:
			self.assertEqual(teamwork.mention_note(main, "@Manufacturing hello", OWNER), "")
		read.assert_not_called()

	def test_the_good_at_line_skips_the_briefs_title(self):
		row = frappe._dict(instructions="## Job\n\nHelp with the daily ERP work.")
		self.assertEqual(teamwork._good_at(row), "Help with the daily ERP work.")


class TestAskWait(TeamCase):
	"""The wait inside the tool request. The answer comes from ANOTHER DB connection here, as the
	answering turn's finalize does in a worker: a same-connection answer would be visible to the
	waiting request without the fresh snapshot and the row lock that ``_wait`` depends on."""

	def answer_later(self, after: float, text: str) -> None:
		"""The fake turn stays open; ``after`` seconds later its answer is recorded on a
		connection of its own."""
		site = frappe.local.site
		self.errors = []

		def settle(conversation):
			frappe.init(site=site)
			frappe.connect()
			try:
				frappe.get_doc(
					{
						"doctype": MSG,
						"conversation": conversation,
						"seq": 1,
						"role": "assistant",
						"content": text,
					}
				).insert(ignore_permissions=True)
				frappe.db.commit()
				teamwork.settled(conversation, False, None)
			except Exception as e:  # pragma: no cover
				self.errors.append(e)
			finally:
				frappe.destroy()

		def turn(conversation, prompt, **kw):
			self.timer = threading.Timer(after, settle, [conversation])
			self.timer.start()
			return {"run_id": "run-1"}

		self.enqueue.side_effect = turn

	def timed_ask(self):
		started = time.monotonic()
		out = self.ask()
		return out, time.monotonic() - started

	def answer_lines(self, ask: str) -> list[str]:
		return [m.content for m in self.lines(self.asking_chat) if m.ref_name == f"{ask}:answer"]

	def test_an_ask_with_no_answer_gives_the_web_worker_back_inside_the_hold_budget(self):
		"""The break: a wait as long as the answer (it was 25 s) keeps one web worker per ask."""
		self._start(patch.object(teamwork, "HOLD_SECONDS", REAL_HOLD))
		self.agents()
		self.settle_with = None
		out, held = self.timed_ask()
		self.assertLess(held, HOLD_BUDGET_SECONDS)
		self.assertIn("has not answered yet", out["note"])
		self.assertEqual(frappe.db.get_value(ASK, {"asked_agent": self.mate.name}, "waiter_gone"), 1)

	def test_an_answer_from_another_connection_ends_the_wait_early_and_comes_back_once(self):
		self._start(patch.object(teamwork, "HOLD_SECONDS", 6))
		self.agents()
		self.answer_later(1.0, "From the worker.")
		out, held = self.timed_ask()
		self.timer.join()
		self.assertEqual(self.errors, [])
		self.assertEqual(out.get("answer"), "From the worker.")
		self.assertLess(held, 4, "the wait ends on the answer's signal, not at its limit")
		ask = frappe.db.get_value(ASK, {"asked_agent": self.mate.name}, "name")
		self.assertEqual(self.answer_lines(ask), ["Manufacturing answered: From the worker."])
		self.assertFalse(frappe.db.get_value(CONV, self.asking_chat, "pending_agent_notes"))

	def test_an_answer_is_recorded_when_the_asker_gave_up_after_finalize_began_its_snapshot(self):
		"""The break: the answering turn's finalize has read the ask (its snapshot is open), then the
		asker commits ``waiter_gone``; the locking read then fails with "Record has changed since
		last read" (1020), ``settled`` swallows it and the answer is lost until the sweep fails the
		ask. With a short wait nearly every ask gives up before its answer, so this is the main path."""
		from frappe.database import get_db

		self.agents()
		self.settle_with = None
		self.ask()
		ask = frappe.get_doc(ASK, {"asked_agent": self.mate.name})
		frappe.db.set_value(ASK, ask.name, "waiter_gone", 0, update_modified=False)
		frappe.get_doc(
			{
				"doctype": MSG,
				"conversation": ask.asked_conversation,
				"seq": 1,
				"role": "assistant",
				"content": "Here it is.",
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		self.assertEqual(frappe.db.get_value(ASK, ask.name, "status"), "Asking")  # the snapshot opens
		conf = frappe.conf
		asker = get_db(
			socket=conf.db_socket,
			host=conf.db_host,
			port=conf.db_port,
			user=conf.db_user or conf.db_name,
			password=conf.db_password,
			cur_db_name=conf.db_name,
		)
		try:
			asker.sql("update `tabJarvis Agent Ask` set waiter_gone = 1 where name = %s", ask.name)
			asker.commit()
		finally:
			asker.close()
		teamwork.settled(ask.asked_conversation, False, None)
		self.assertEqual(frappe.db.get_value(ASK, ask.name, "status"), "Answered")
		self.assertEqual(self.answer_lines(ask.name), ["Manufacturing answered: Here it is."])

	def test_an_answer_at_the_wait_limit_is_returned_or_posted_never_both_never_lost(self):
		"""The asker gives up and the answer lands in the same moment, on two connections: the
		answer reaches the asking agent once (the tool result, or the note of a late answer) and the
		person reads one answer line."""
		self._start(patch.object(teamwork, "HOLD_SECONDS", 1))
		self.agents()
		for after in (0.9, 1.0, 1.1):
			with self.subTest(after=after):
				text = f"Answer after {after} s."
				self.answer_later(after, text)
				out = self.ask()
				self.timer.join()
				self.assertEqual(self.errors, [])
				frappe.db.commit()  # a new snapshot: the other connection wrote after ours began
				ask = frappe.get_all(
					ASK, filters={"asked_agent": self.mate.name}, order_by="creation desc", pluck="name"
				)[0]
				self.assertEqual(frappe.db.get_value(ASK, ask, "status"), "Answered")
				self.assertEqual(self.answer_lines(ask), [f"Manufacturing answered: {text}"])
				notes = frappe.db.get_value(CONV, self.asking_chat, "pending_agent_notes") or ""
				self.assertNotEqual("answer" in out, text in notes, "inline or as a late note, exactly one")


class TestQuickAsk(TeamCase):
	"""The quick path (E1, option A): one tool-less model call inside the tool request, before the
	full answering turn. The model is faked at its HTTP door (``llm_task_client._call_route``)."""

	def setUp(self):
		super().setUp()
		self._start(patch.dict(frappe.conf, {teamwork.QUICK_SWITCH: 1}))
		self._start(patch.object(teamwork, "HOLD_SECONDS", REAL_HOLD))
		self.quick_reply = {"answer": "Plan Widget A a week ahead.", "needs_read": False}

	def asks_line(self) -> list[str]:
		return [m.content for m in self.lines(self.asking_chat)]

	def share(self, row):
		with _as(OWNER):
			doc = frappe.get_doc(DOCTYPE, row.name)
			doc.visibility = "Shared"
			doc.set("access", [{"principal_type": "User", "principal": OTHER}])
			doc.save()

	def test_a_question_its_notes_answer_comes_back_inline_with_no_chat_and_one_count(self):
		"""The break: a quick answer that starts a turn anyway, is not counted, hides from the person,
		or reads as checked against records."""
		from jarvis.chat import admission

		self.agents()
		held = admission.routine_slots_held()
		out = self.ask(question="How early should we plan Widget A?")
		self.assertEqual(out["answer"], "Plan Widget A a week ahead.")
		self.assertEqual(out["answered_by"], "Manufacturing")
		self.assertIn("not checked against records", out["note"])
		self.enqueue.assert_not_called()
		ask = frappe.db.get_value(
			ASK, {"asked_agent": self.mate.name}, ["status", "asked_conversation", "answer"], as_dict=True
		)
		self.assertEqual((ask.status, ask.asked_conversation, ask.answer), ("Answered", None, out["answer"]))
		self.assertEqual(door.runs_today(self.mate.name, OWNER), 1)
		self.assertEqual(
			self.asks_line(),
			[
				"Asking Manufacturing: How early should we plan Widget A?",
				"Manufacturing answered from its notes: Plan Widget A a week ahead.",
			],
		)
		self.assertEqual(admission.routine_slots_held(), held, "the model slot is given back")

	def test_every_gate_runs_before_the_quick_call(self):
		"""The break: the quick call moved above a gate, so an agent the asker may not ask (or one
		whose budget is used up) still answers from its brief and notes."""
		self.agents()
		other = self.make_agent(
			OTHER,
			agent_name="Not yours",
			visibility="Shared",
			access=[{"principal_type": "User", "principal": OWNER}],
		)
		with self.subTest(case="budget used up"), patch.object(door, "_max_runs", return_value=0):
			self.assertRaises(PermissionDeniedError, self.ask)
		with self.subTest(case="another owner's agent"):
			self.assertRaises(PermissionDeniedError, self.ask, other.name)
		with self.subTest(case="can be asked off"):
			frappe.db.set_value(DOCTYPE, self.mate.name, "can_be_asked", 0)
			self.assertRaises(PermissionDeniedError, self.ask)
		self.assertEqual(self.model_calls, [])
		self.assertFalse(frappe.db.exists(ASK, {"asker_agent": self.asker.name}))

	def test_the_quick_call_has_no_tools_a_closed_answer_shape_and_fits_the_hold(self):
		"""The break: a tool (any act) slipping into the call, an open schema, or a call allowed to
		run past the hold budget."""
		self.agents()
		self.ask()
		(call,) = self.model_calls
		self.assertLessEqual(
			set(call), {"prompt", "input", "schema", "maxTokens", "timeoutMs", "read_timeout"}
		)
		self.assertEqual(call["schema"]["additionalProperties"], False)
		self.assertEqual(set(call["schema"]["properties"]), {"answer", "needs_read"})
		self.assertLessEqual(call["read_timeout"], REAL_HOLD)
		self.assertLessEqual(call["timeoutMs"], REAL_HOLD * 1000)

	def test_anything_but_a_plain_answer_falls_back_to_the_full_turn_with_the_same_count(self):
		"""The break: a quick path that says "needs a read" or fails and then gives no answer, raises
		to the asking agent, or counts the ask twice (or not at all)."""
		from jarvis.chat import admission
		from jarvis.triggers.llm_task_client import LLMTaskError

		self.agents()
		replies = {
			"needs a read": NEEDS_READ,
			"an answer flagged as needing a read": {"answer": "320 in stock", "needs_read": True},
			"an empty answer": {"answer": "  ", "needs_read": False},
			"a time-out": LLMTaskError("llm-task request timed out"),
			"an HTTP error": lambda: (500, b'{"ok": false}'),
			"not JSON": lambda: (200, b"<html>"),
			"a bad answer shape": {"answer": ["x"], "needs_read": False},
		}
		held = admission.routine_slots_held()
		for count, (case, reply) in enumerate(replies.items(), start=1):
			with self.subTest(case=case):
				self.quick_reply = reply
				self.enqueue.reset_mock()
				out = self.ask()
				self.assertEqual(out.get("answer"), self.answer)
				self.enqueue.assert_called_once()
				self.assertEqual(door.runs_today(self.mate.name, OWNER), count)
				self.assertEqual(self.asks_line()[-1], f"Manufacturing answered: {self.answer}")
		self.assertEqual(admission.routine_slots_held(), held)

	def test_no_free_model_slot_or_the_switch_off_skips_the_quick_call(self):
		"""The break: quick calls taking every model slot from typed chat, or a site that turned the
		quick path off still calling the model."""
		from jarvis.chat import admission

		self.agents()
		with patch.object(admission, "_try_routine_slot", return_value=False):
			self.assertEqual(self.ask()["answer"], self.answer)
		with patch.dict(frappe.conf, {teamwork.QUICK_SWITCH: 0}):
			self.assertEqual(self.ask()["answer"], self.answer)
		self.assertEqual(self.model_calls, [])
		self.assertEqual(self.enqueue.call_count, 2)

	def test_the_quick_call_sees_the_asked_agents_memory_of_this_person_only_and_only_when_on(self):
		"""Memory scope: the asked agent's notes about the ASKING person, never another person's, never
		the asking agent's, and none while the asked agent's memory is off."""
		from jarvis.agents import memory

		self.agents()
		for row in (self.mate, self.asker):
			self.share(row)
		memory.write(self.mate.name, OWNER, "owner secret", memory.EMPTY_VERSION)
		memory.write(self.mate.name, OTHER, "other fact", memory.EMPTY_VERSION)
		memory.write(self.asker.name, OTHER, "asker note", memory.EMPTY_VERSION)
		for enabled in (1, 0):
			with self.subTest(memory_enabled=enabled):
				frappe.db.set_value(DOCTYPE, self.mate.name, "memory_enabled", enabled)
				self.model_calls.clear()
				self.ask(user=OTHER)
				sent = self.model_calls[0]["input"]
				self.assertNotIn("owner secret", sent)
				self.assertNotIn("asker note", sent)
				self.assertEqual("other fact" in sent, bool(enabled))
				self.assertIn("List overdue Sales Invoices", sent, "the asked agent's brief")

	def test_the_quick_call_runs_on_the_asked_agents_own_model_when_the_pool_offers_it(self):
		"""The break: every quick answer on the workspace's main model though the agent picked its own."""
		self.agents()
		frappe.db.set_value(DOCTYPE, self.mate.name, "model_ref", "prov/m2")
		self.pool = [{"provider": "prov", "model": "m1"}, {"provider": "prov", "model": "m2"}]
		self.ask()
		self.assertEqual((self.model_calls[0]["provider"], self.model_calls[0]["model"]), ("prov", "m2"))

	def test_the_quick_call_counts_toward_the_asking_persons_tokens_and_never_fails_the_ask(self):
		"""The break: quick calls outside the person's token cap, or a counting error that loses the
		answer."""
		from jarvis.chat import usage

		self.agents()
		settings = usage.get_or_create_user_settings(OWNER).name
		before = frappe.db.get_value("Jarvis User Settings", settings, "total_tokens") or 0
		self.ask()
		self.assertGreater(frappe.db.get_value("Jarvis User Settings", settings, "total_tokens"), before)
		with patch.object(usage, "record_routine_usage", side_effect=RuntimeError("no")):
			self.assertEqual(self.ask()["answer"], "Plan Widget A a week ahead.")

	def test_after_a_quick_call_that_ran_the_full_turn_gets_no_wait(self):
		"""The break: the tool request sleeping out the rest of the hold after the quick call said
		"needs a read". A full turn takes 7 s at best and at most 4 s are left, so that wait can
		never bring an answer back: it only keeps the web worker. Also the break of each step
		taking a whole budget of its own."""
		self._start(patch.object(teamwork, "HOLD_SECONDS", REAL_HOLD))
		self.agents()
		self.settle_with = None
		started = time.monotonic()
		out = self.ask()
		self.assertLess(time.monotonic() - started, 3)
		self.assertIn("has not answered yet", out["note"])
		self.assertEqual(len(self.model_calls), 1)
		self.assertEqual(frappe.db.get_value(ASK, {"asked_agent": self.mate.name}, "waiter_gone"), 1)

	def test_a_quick_ask_with_no_chat_passes_the_sweep_and_goes_with_the_agent(self):
		"""The break: the sweep failing an answered quick ask (or posting "could not answer" for it),
		or the clean-up of a deleted agent stopping on an ask that has no answering chat."""
		self.agents()
		self.ask()
		ask = frappe.db.get_value(ASK, {"asked_agent": self.mate.name}, "name")
		old = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-1)
		frappe.db.set_value(ASK, ask, "creation", old, update_modified=False)
		lines = self.asks_line()
		teamwork.sweep()
		teamwork.drop_leftover_sessions()
		self.assertEqual(frappe.db.get_value(ASK, ask, "status"), "Answered")
		self.assertEqual(self.asks_line(), lines)
		self.assertEqual(self.deleted, [], "no runtime session is touched")
		teamwork.delete_for_agent(self.mate.name)
		self.assertFalse(frappe.db.exists(ASK, ask))
