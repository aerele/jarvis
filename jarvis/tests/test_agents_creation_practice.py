"""Try it after creation (M-164): the open chat, the marks, turn off, owner only, go live. A try runs
one routine (``practice.start(agent, routine)``)."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import api_agents, api_routines, door, runner, triggers
from jarvis.agents.creation import api, create, practice
from jarvis.agents.creation import engine as engine_mod
from jarvis.agents.creation import plan as plan_mod
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_creation_engine import CreationCase, _make_part, _make_setup


class PracticeCase(CreationCase):
	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self._start(patch.object(runner, "start", side_effect=lambda routine, **kw: f"RUN-{routine}"))
		self._start(patch.object(practice, "_run_status", return_value="completed"))

	def made_agent(self, two: bool = False) -> str:
		"""A draft agent made by the creation flow with one routine (two when asked)."""
		parts = [_make_part(OWNER, key="je", title="Journal Entry")]
		if two:
			parts.append(_make_part(OWNER, key="pe", title="Payment Entry", doctype="Payment Entry"))
		setup = _make_setup(
			OWNER,
			parts,
			identity_json=json.dumps({"agent_name": "Practice helper"}),
			answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			return create.create(setup.name)["agent"]

	def routines(self, agent: str) -> list[str]:
		return [
			r["routine"] for r in json.loads(frappe.db.get_value(DOCTYPE, agent, "practice_json"))["routines"]
		]

	def try_each(self, agent: str) -> dict:
		"""Try every routine that is on, one at a time; the last report."""
		out = None
		for routine in self.routines(agent):
			out = practice.start(agent, routine)
		return out

	def chat_refusal(self, agent: str):
		try:
			door.check(agent, OWNER, kind="chat")
		except frappe.ValidationError as e:
			return e
		return None


class TestDraftChat(PracticeCase):
	def test_a_draft_chats_before_and_during_practice(self):
		"""The owner of a draft must never be held out of its chat by the practice."""
		agent = self.made_agent()
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "needs_practice"), 1)
		self.assertIsNone(self.chat_refusal(agent))
		door.check(agent, OWNER, kind="try")
		with _as(OWNER):
			self.try_each(agent)
			self.assertFalse(practice.report(agent)["chat_open"])
			wrong = practice.mark(agent, self.routines(agent)[0], "wrong")
		self.assertFalse(wrong["chat_open"])
		self.assertIsNone(self.chat_refusal(agent))
		with _as(OWNER):
			right = practice.mark(agent, self.routines(agent)[0], "right")
		self.assertTrue(right["chat_open"])

	def test_an_old_draft_without_the_practice_flag_keeps_chatting(self):
		"""Drafts made before this change have no practice; locking them would strand them."""
		agent = self.make_agent(OWNER, is_draft=1)
		self.assertIsNone(self.chat_refusal(agent.name))

	def test_a_run_that_did_not_finish_cannot_be_marked_right(self):
		"""'Right' on a run that stopped with an error would open the chat on broken work."""
		agent = self.made_agent()
		with _as(OWNER):
			self.try_each(agent)
			with (
				patch.object(practice, "_run_status", return_value="failed"),
				self.assertRaises(frappe.ValidationError),
			):
				practice.mark(agent, self.routines(agent)[0], "right")


class TestTurnOff(PracticeCase):
	def test_turning_off_the_wrong_routine_opens_the_chat_when_the_rest_are_right(self):
		"""A routine she drops must stop blocking the chat, and must leave the plan so it stays off."""
		agent = self.made_agent(two=True)
		first, second = self.routines(agent)
		with _as(OWNER):
			self.try_each(agent)
			practice.mark(agent, first, "right")
			self.assertFalse(practice.report(agent)["chat_open"])
			report = practice.turn_off(agent, second)
		self.assertTrue(report["chat_open"])
		setup_plan = json.loads(frappe.db.get_value("Jarvis Agent Setup", {"agent": agent}, "plan_json"))
		self.assertEqual({p["enabled"] for p in setup_plan if p["work_part"]}, {True, False})


class TestOwnerOnly(PracticeCase):
	def test_another_person_cannot_use_any_practice_endpoint(self):
		"""Practice runs the owner's routines and shows her records: nobody else may call it."""
		agent = self.made_agent()
		routine = self.routines(agent)[0]
		with _as(OTHER):
			for call in (
				lambda: api.practice_start(agent, routine),
				lambda: api.practice(agent),
				lambda: api.practice_mark(agent, routine, "right"),
				lambda: api.practice_turn_off(agent, routine),
			):
				with self.assertRaises(frappe.PermissionError):
					call()


class TestGoLive(PracticeCase):
	def test_go_live_switches_on_only_the_routines_left_on(self):
		"""A routine she turned off in practice must not start running when the agent goes live."""
		agent = self.made_agent(two=True)
		first, second = self.routines(agent)
		with _as(OWNER):
			self.try_each(agent)
			practice.mark(agent, first, "right")
			practice.turn_off(agent, second)
			api_agents.take_live(agent)
		self.assertEqual(frappe.db.get_value("Jarvis Routine", first, "enabled"), 1)
		self.assertEqual(frappe.db.get_value("Jarvis Routine", second, "enabled"), 0)

	def test_go_live_without_a_try_leaves_the_routines_off_and_not_held(self):
		"""A draft goes live untried, but a routine nobody checked must not start by itself. Live, its
		switch is real again: an ask-first routine need not be tried."""
		agent = self.made_agent()
		routine = self.routines(agent)[0]
		with _as(OWNER):
			api_agents.take_live(agent)
			dto = api_routines.list_routines(agent)["data"][0]
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "is_draft"), 0)
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "needs_practice"), 1)
		self.assertEqual(frappe.db.get_value("Jarvis Routine", routine, "enabled"), 0)
		self.assertIsNone(dto["practice"])
		self.assertEqual(dto["try"], {"must": False, "tried": False, "right": False})

	def test_go_live_switches_on_only_the_routines_marked_right(self):
		"""A routine marked wrong is still ON in the practice: go live must not start it."""
		agent = self.made_agent(two=True)
		first, second = self.routines(agent)
		with _as(OWNER):
			self.try_each(agent)
			practice.mark(agent, first, "right")
			practice.mark(agent, second, "wrong")
			held = {r["name"]: r["practice"] for r in api_routines.list_routines(agent)["data"]}
			api_agents.take_live(agent)
		# the draft's row says which one starts at go live
		self.assertEqual(held, {first: {"included": True, "right": True}, second: {"included": True}})
		self.assertEqual(frappe.db.get_value("Jarvis Routine", first, "enabled"), 1)
		self.assertEqual(frappe.db.get_value("Jarvis Routine", second, "enabled"), 0)


class TestGoLiveReadsFresh(PracticeCase):
	def test_after_go_live_no_routine_is_still_held_for_practice(self):
		"""The panel read the routines while the agent was a draft: after go live the server must say
		nothing is waiting, so the card cannot keep showing 'needs a practice run'."""
		agent = self.made_agent(two=True)
		first, second = self.routines(agent)
		with _as(OWNER):
			self.try_each(agent)
			practice.mark(agent, first, "right")
			practice.mark(agent, second, "right")
			self.assertTrue(all(r["practice"] for r in api_routines.list_routines(agent)["data"]))
			live = api_agents.go_live(agent)["data"]
			self.assertEqual([r["practice"] for r in api_routines.list_routines(agent)["data"]], [None, None])
		self.assertFalse(live["draft"])


class TestCardOnlyCountsRoutinesThatAreOn(PracticeCase):
	def test_an_off_routine_is_left_out_and_its_schedule_words_match_the_final_check(self):
		agent = self.made_agent(two=True)
		first, second = self.routines(agent)
		with _as(OWNER):
			report = practice.turn_off(agent, second)
		made = report["made_with"]
		self.assertEqual([r["routine"] for r in made["routines"]], [first])
		self.assertEqual(
			made["left_out"], [next(r["title"] for r in report["routines"] if r["routine"] == second)]
		)
		self.assertEqual(report["routines_on"], 1)
		label = plan_mod.WHEN[plan_mod.DEFAULT_WHEN][0]
		self.assertEqual({r["when_words"] for r in report["routines"]}, {label})

	def test_a_row_with_no_saved_routine_still_reads_the_final_checks_words(self):
		"""A row switched off whose app was missing has no routine: its words came out as 'Only when I ask'."""
		prow = {"when": "daily_0900"}
		self.assertEqual(practice.when_words(prow, frappe._dict()), plan_mod.WHEN["daily_0900"][0])

	def test_the_card_lists_one_line_per_thing(self):
		agent = self.made_agent(two=True)
		with _as(OWNER):
			report = practice.report(agent)
		self.assertEqual(
			report["purpose"]["will"],
			["Journal Entry: prepares Submit", "Payment Entry: prepares Submit"],
		)
		self.assertIsInstance(report["reads_as"], list)
		self.assertGreater(len(report["reads_as"]), 1)


class TestLiveAgentAndChatOnly(PracticeCase):
	def test_all_routines_off_means_chat_is_open(self):
		"""A chat-only helper has nothing to practise."""
		agent = self.made_agent()
		with _as(OWNER):
			report = practice.turn_off(agent, self.routines(agent)[0])
		self.assertTrue(report["chat_open"])
		self.assertIsNone(self.chat_refusal(agent))

	def test_a_plan_with_every_routine_off_creates_an_agent_whose_chat_is_open(self):
		part = _make_part(OWNER)
		setup = _make_setup(
			OWNER,
			[part],
			identity_json=json.dumps({"agent_name": "Quiet helper"}),
			answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			engine_mod.set_plan(setup.name, [{"key": "journal_entry", "enabled": False}])
			agent = create.create(setup.name)["agent"]
			self.assertTrue(practice.report(agent)["chat_open"])
		self.assertIsNone(self.chat_refusal(agent))

	def test_right_on_a_live_agent_keeps_the_routine_off_until_switch_on(self):
		"""After Right the person is asked "Switch it on?": Keep it off must leave it off."""
		agent = self.made_agent()
		frappe.db.set_value(DOCTYPE, agent, "is_draft", 0)
		self.assertIsNone(self.chat_refusal(agent))
		routine = self.routines(agent)[0]
		with _as(OWNER):
			self.try_each(agent)
			practice.mark(agent, routine, "right")
		self.assertEqual(frappe.db.get_value("Jarvis Routine", routine, "enabled"), 0)

	def test_practice_refuses_a_live_agent_with_nothing_to_practise(self):
		agent = self.make_agent(OWNER)
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			practice.report(agent.name)


class TestAddToKeepsRoutines(PracticeCase):
	def add_to(self, agent: str, part_names: list[str]) -> dict:
		setup = _make_setup(
			OWNER,
			[frappe.get_doc("Jarvis Work Part", n) for n in part_names],
			identity_json=json.dumps({"agent_name": "x"}),
			answers_json=json.dumps({"add_to": agent, "never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			return create.create(setup.name)

	def linked(self, agent: str) -> dict:
		return {r.work_part: r.routine for r in frappe.get_doc(DOCTYPE, agent).work_parts}

	def test_adding_with_an_overlapping_part_keeps_both_routines_linked_and_in_the_report(self):
		"""A part the agent already has a routine for is skipped: its routine must stay linked, in
		the practice and in the report, with its verdict (it was dropped when practice_json was reset)."""
		agent = self.made_agent(two=True)
		before = self.linked(agent)
		self.assertEqual(len(self.routines(agent)), 2)
		first = self.routines(agent)[0]
		with _as(OWNER):
			self.try_each(agent)
			practice.mark(agent, first, "right")
		invoice = _make_part(OWNER, key="si", title="Sales Invoice", doctype="Sales Invoice")
		out = self.add_to(agent, [*before, invoice.name])  # both old parts again, plus a new one
		self.assertEqual(out["routines"], 1)
		after = self.linked(agent)
		self.assertEqual({k: after[k] for k in before}, before)  # no old link lost or re-pointed
		self.assertTrue(after[invoice.name])
		data = json.loads(frappe.db.get_value(DOCTYPE, agent, "practice_json"))
		self.assertEqual({r["routine"] for r in data["routines"]}, set(after.values()))
		self.assertEqual([r["verdict"] for r in data["routines"] if r["routine"] == first], ["right"])
		with _as(OWNER):
			report = practice.report(agent)
		self.assertEqual({r["routine"] for r in report["routines"]}, set(after.values()))
		self.assertEqual(report["routines_on"], 3)
		self.assertEqual(report["routines_right"], 1)
		for routine in after.values():
			self.assertTrue(frappe.db.exists("Jarvis Routine", routine))

	def test_adding_only_a_part_it_already_has_is_refused_in_words_and_changes_nothing(self):
		agent = self.made_agent()
		before, routines = self.linked(agent), self.routines(agent)
		out = self.add_to(agent, list(before))
		self.assertFalse(out["created"])
		self.assertEqual(
			[(i["id"], i["message"]) for i in out["gate"]["hard"] if not i["ok"]],
			[("NEW", "Nothing new to add. Practice helper already does this work.")],
		)
		self.assertEqual(self.linked(agent), before)
		self.assertEqual(self.routines(agent), routines)
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "needs_practice"), 1)

	def test_the_final_check_marks_what_the_agent_already_has_and_counts_only_the_new_rows(self):
		agent = self.made_agent()
		invoice = _make_part(OWNER, key="si", title="Sales Invoice", doctype="Sales Invoice")
		setup = _make_setup(
			OWNER,
			[*[frappe.get_doc("Jarvis Work Part", n) for n in self.linked(agent)], invoice],
			identity_json=json.dumps({"agent_name": "x"}),
			answers_json=json.dumps({"add_to": agent, "never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			view = api.run_gate(setup.name)
		rows = {r["key"]: r for r in view["routine_plan"]}
		self.assertEqual(rows["je"]["existing"], "Practice helper")
		self.assertFalse(rows["je"]["enabled"])
		self.assertNotIn("existing", rows["si"])
		self.assertTrue(rows["si"]["enabled"])
		self.assertTrue(view["gate"]["passed"])
		with _as(OWNER):  # a switch on the old row is ignored: it is not hers to toggle here
			after = api.set_plan(setup.name, [{"key": "je", "enabled": True}])
		self.assertFalse({r["key"]: r for r in after["routine_plan"]}["je"]["enabled"])


class TestReportShowsWhatItWouldSend(PracticeCase):
	def reminder_agent(self) -> tuple[str, str]:
		part = _make_part(OWNER, key="si", title="Sales Invoice", doctype="Sales Invoice")
		setup = _make_setup(
			OWNER,
			[part],
			identity_json=json.dumps({"agent_name": "Reminder helper"}),
			answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			agent = create.create(setup.name)["agent"]
		return agent, self.routines(agent)[0]

	def test_a_routine_that_ends_with_an_email_shows_the_mail_and_stops_before_send(self):
		agent, routine = self.reminder_agent()
		dto = {
			"steps": [{"step_no": n, "status": "ok"} for n in (1, 2, 3)],
			# longer than a label's cap: the person must see the whole mail before marking it right
			"test": {
				"changes": [
					{
						"to": "a@b.com",
						"subject": "Overdue",
						"body": "Please pay <b>SINV-1</b>." + " Thank you." * 60,
					}
				]
			},
		}
		with _as(OWNER), patch("jarvis.agents.api_routines.run_dto", return_value=dto):
			self.try_each(agent)
			item = practice.report(agent)["routines"][0]
		self.assertEqual(
			item["would_send"],
			{"to": "a@b.com", "subject": "Overdue", "body": "Please pay SINV-1." + " Thank you." * 60},
		)
		self.assertEqual(item["steps"][-1]["state"], "stopped")
		self.assertEqual(item["steps"][-1]["note"], "stopped before send")
		self.assertNotIn("note", item["steps"][0])

	def test_a_routine_with_no_planned_write_has_no_mail_to_show(self):
		agent, _routine = self.reminder_agent()
		with (
			_as(OWNER),
			patch("jarvis.agents.api_routines.run_dto", return_value={"steps": [], "test": {"changes": []}}),
		):
			self.try_each(agent)
			self.assertIsNone(practice.report(agent)["routines"][0]["would_send"])


class TestFailedPracticeSaysWhy(PracticeCase):
	def test_a_failed_run_shows_its_reason_and_a_finished_one_does_not(self):
		agent = self.made_agent()
		reason = "The model did not answer for any of the 1 items. Try the run again later."
		with _as(OWNER):
			self.try_each(agent)
			with (
				patch.object(practice, "_run_status", return_value="failed"),
				patch.object(practice, "_run_error", return_value=reason),
			):
				row = practice.report(agent)["routines"][0]
			ok = practice.report(agent)["routines"][0]
		self.assertTrue(row["failed"])
		self.assertEqual(row["error"], reason)
		self.assertFalse(ok["failed"])
		self.assertEqual(ok["error"], "")


class TestModelSignInExpired(PracticeCase):
	def ask(self, status: int, message: str):
		from jarvis.agents.steps import think

		body = json.dumps({"ok": False, "error": {"message": message}}).encode()
		with patch("jarvis.triggers.llm_task_client._call_route", return_value=(status, body)):
			try:
				think._ask(None, "p", {}, {}, None)
			except think.StepError as e:
				return e.message
		return None

	def test_an_expired_model_sign_in_gets_its_own_sentence_and_other_failures_keep_the_old_one(self):
		from jarvis.agents.steps import think

		for message in ("Failed to authenticate", "OAuth token has expired"):
			self.assertEqual(self.ask(500, message), think.SIGN_IN_EXPIRED)
		self.assertEqual(self.ask(500, "upstream timeout"), think.NO_ANSWER)


class TestOffRowsAndLiveAddTo(PracticeCase):
	"""A routine switched off in the final check is still made and linked; add-to on a live agent
	asks for practice and shows it on the routine."""

	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.agents.agent_apps.connected_apps", return_value=[{"key": "gmail"}]))
		# the step check reads the connector's allowed actions and test: the sign-in is what these tests assume
		for target in ("jarvis.connectors.broker.is_safe_read", "jarvis.connectors.broker.has_passed_test"):
			self._start(patch(target, return_value=True))
		self._start(patch("jarvis.connectors.policy.argument_error", return_value=None))
		if not frappe.db.exists(
			"Jarvis Connector", {"key": "gmail"}
		):  # an agent can only hold an app that exists
			frappe.get_doc(
				{
					"doctype": "Jarvis Connector",
					"key": "gmail",
					"label": "Gmail",
					"scope": "Shared",
					"enabled": 1,
					"base_url": "https://example.invalid/mcp",
					"allowed_actions": [
						{"action": "search_threads", "allowed": 1, "read_only": 1, "destructive": 0}
					],
				}
			).insert(ignore_permissions=True)

	def make_with_off_gmail_row(self) -> str:
		parts = [
			_make_part(OWNER, key="je", title="Journal Entry"),
			_make_part(OWNER, key="purchase_invoice", title="Purchase Invoice", doctype="Purchase Invoice"),
		]
		setup = _make_setup(
			OWNER,
			parts,
			identity_json=json.dumps({"agent_name": "Off row helper"}),
			answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			engine_mod.set_plan(setup.name, [{"key": "purchase_invoice", "enabled": False}])
			return create.create(setup.name)["agent"]

	def test_a_routine_switched_off_in_the_final_check_is_saved_off_and_linked(self):
		"""Skipping an OFF row would leave the person no way to turn it on later."""
		agent = self.make_with_off_gmail_row()
		linked = {r.work_part: r.routine for r in frappe.get_doc(DOCTYPE, agent).work_parts}
		self.assertEqual(len(linked), 2)
		self.assertTrue(all(linked.values()))
		items = {
			i["routine"]: i
			for i in json.loads(frappe.db.get_value(DOCTYPE, agent, "practice_json"))["routines"]
		}
		self.assertEqual(sorted(i["enabled"] for i in items.values()), [False, True])
		for routine in linked.values():
			self.assertEqual(frappe.db.get_value("Jarvis Routine", routine, "enabled"), 0)
		with _as(OWNER):
			titles = {r["title"] for r in api_routines.list_routines(agent)["data"]}
		self.assertEqual(len(titles), 2)

	def test_add_to_never_drops_an_existing_off_routine(self):
		agent = self.make_with_off_gmail_row()
		before = {r.work_part: r.routine for r in frappe.get_doc(DOCTYPE, agent).work_parts}
		invoice = _make_part(OWNER, key="si", title="Sales Invoice", doctype="Sales Invoice")
		setup = _make_setup(
			OWNER,
			[*[frappe.get_doc("Jarvis Work Part", n) for n in before], invoice],
			identity_json=json.dumps({"agent_name": "x"}),
			answers_json=json.dumps({"add_to": agent, "never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			create.create(setup.name)
		after = {r.work_part: r.routine for r in frappe.get_doc(DOCTYPE, agent).work_parts}
		self.assertEqual({k: after[k] for k in before}, before)
		self.assertEqual(len(after), 3)

	def test_adding_to_a_live_agent_saves_the_new_routine_off_and_its_switch_is_real(self):
		agent = self.made_agent()
		frappe.db.set_value(DOCTYPE, agent, {"is_draft": 0, "needs_practice": 0, "practice_json": ""})
		invoice = _make_part(OWNER, key="si", title="Sales Invoice", doctype="Sales Invoice")
		setup = _make_setup(
			OWNER,
			[invoice],
			identity_json=json.dumps({"agent_name": "x"}),
			answers_json=json.dumps({"add_to": agent, "never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			create.create(setup.name)
			new = self.routines(agent)[-1]
			self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "needs_practice"), 1)
			self.assertEqual(frappe.db.get_value("Jarvis Routine", new, "enabled"), 0)
			dto = next(r for r in api_routines.list_routines(agent)["data"] if r["name"] == new)
			self.assertIsNone(dto["practice"])
			# it asks before its changes, so it need not be tried: the switch puts it on at once
			on = api_routines.set_routine_enabled(new, 1)["data"]
			self.assertEqual((on["practice"], on["enabled"]), (None, 1))


class TestDraftToggle(PracticeCase):
	def test_switching_a_draft_routine_on_includes_it_in_the_practice_and_never_runs_it(self):
		"""A 417 on a draft left the practice gate with no way to include a routine."""
		agent = self.made_agent()
		routine = self.routines(agent)[0]
		with _as(OWNER):
			practice.turn_off(agent, routine)
			self.assertTrue(practice.report(agent)["chat_open"])
			out = api_routines.set_routine_enabled(routine, 1)
			self.assertEqual(out["data"]["practice"], {"included": True})
			self.assertEqual(out["data"]["enabled"], 0)
			self.assertFalse(practice.report(agent)["chat_open"])
			self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "needs_practice"), 1)
			# the routine would be due, but the scheduler only starts routines that are switched on
			frappe.db.set_value(
				"Jarvis Routine",
				routine,
				{"trigger_type": "schedule", "cron": "* * * * *", "next_run_at": "2000-01-01 00:00:00"},
			)
			runner.start.reset_mock()
			triggers.run_due_routines()
			runner.start.assert_not_called()
			self.assertEqual(
				api_routines.set_routine_enabled(routine, 0)["data"]["practice"], {"included": False}
			)
			self.assertTrue(practice.report(agent)["chat_open"])

	def test_another_person_cannot_switch_it(self):
		agent = self.made_agent()
		routine = self.routines(agent)[0]
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_routines.set_routine_enabled(routine, 1)


class TestRealDryRun(CreationCase):
	"""A real dry run of the Sales Invoice reminder routine (no mock of the runner or the report)."""

	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		self._start(patch("jarvis.agents.runner._commit"))
		self._start(patch("jarvis.agents.runner._enqueue"))
		self._start(patch("jarvis.agents.runner._sleep"))
		real = frappe.db.rollback
		self._start(
			patch.object(
				frappe.db,
				"rollback",
				side_effect=lambda *a, **kw: real(*a, **kw) if a or kw.get("save_point") else None,
			)
		)

	def reminder_agent(self) -> str:
		part = _make_part(OWNER, key="si", title="Sales Invoice", doctype="Sales Invoice")
		setup = _make_setup(
			OWNER,
			[part],
			identity_json=json.dumps({"agent_name": "Reminder helper"}),
			answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
		)
		with _as(OWNER):
			return create.create(setup.name)["agent"]

	def dry_run(self, agent: str) -> dict:
		"""Try the agent's one routine for real (the runner executes it here) and return its report row."""
		with _as(OWNER):
			practice.start(agent, self.first(agent))
			run = json.loads(frappe.db.get_value(DOCTYPE, agent, "practice_json"))["routines"][0]["run"]
			runner.execute(run)
			return practice.report(agent)["routines"][0]

	def first(self, agent: str) -> str:
		return json.loads(frappe.db.get_value(DOCTYPE, agent, "practice_json"))["routines"][0]["routine"]

	def test_no_overdue_invoice_says_so_in_words_instead_of_showing_nothing(self):
		"""The dry run stops before the email because there is nothing to write: say that."""
		item = self.dry_run(self.reminder_agent())
		self.assertIsNone(item["would_send"])
		self.assertEqual(item["note"], "No overdue Sales Invoice today, so nothing would be sent.")
		self.assertEqual(item["steps"][-1]["label"], "Email each reminder")
		self.assertEqual(item["steps"][-1]["note"], "stopped before send")

	def test_an_overdue_invoice_shows_the_first_mail_with_its_recipient(self):
		"""The change card names the mail text ``text`` and keeps the address in the call: the report
		must still show to, subject and body."""
		agent = self.reminder_agent()
		invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"name": "SINV-PRACTICE-1",
				"customer": "Practice Customer",
				"docstatus": 1,
			}
		)
		frappe.db.delete("Sales Invoice", {"name": invoice.name})  # a run may commit it past the rollback
		self.addCleanup(frappe.db.delete, "Sales Invoice", {"name": invoice.name})
		invoice.db_insert()  # a bare row: the list step only reads it
		frappe.db.set_value(
			"Sales Invoice",
			invoice.name,
			{
				"status": "Overdue",
				"contact_email": "pay@example.com",
				"outstanding_amount": 50,
				"due_date": "2020-01-01",
			},
			update_modified=False,
		)

		def write(ctx, prompt, unit, schema, model):
			return {
				**{k: unit[k] for k in ("name", "customer", "contact_email", "outstanding_amount")},
				"subject": f"Payment reminder {unit['name']}",
				"body": f"Please pay {unit['name']}, 50 is due.",
			}

		with patch("jarvis.agents.steps.think._ask_in_slot", side_effect=write):
			item = self.dry_run(agent)
		self.assertEqual(
			item["would_send"],
			{
				"to": "pay@example.com",
				"subject": "Payment reminder SINV-PRACTICE-1",
				"body": "Please pay SINV-PRACTICE-1, 50 is due.",
			},
		)
		self.assertEqual(item["note"], "")

	def test_the_run_detail_uses_the_same_step_labels_as_the_practice_card(self):
		from jarvis.agents import run_summary

		agent = self.reminder_agent()
		with _as(OWNER):
			practice.start(agent, self.first(agent))
			run = json.loads(frappe.db.get_value(DOCTYPE, agent, "practice_json"))["routines"][0]["run"]
			runner.execute(run)
			detail = [s["label"] for s in run_summary.one(run)["steps"]]
			card = [s["label"] for s in practice.report(agent)["routines"][0]["steps"]]
		self.assertNotIn("Prepare the changes", " ".join(detail))
		self.assertEqual(detail[-1], "Email each reminder: stopped before send")
		self.assertEqual(detail[:-1], card[:-1])


class TestDeleteCreationMadeAgent(PracticeCase):
	def test_deleting_an_agent_made_by_creation_and_practised_removes_its_routines_and_links(self):
		"""The work part row names the routine, so the routine delete used to fail as a linked doc."""
		agent = self.made_agent()
		routines = self.routines(agent)
		self.assertTrue(routines)
		self.assertTrue(
			frappe.db.exists("Jarvis User Agent Work Part", {"parent": agent, "routine": routines[0]})
		)
		with _as(OWNER):
			self.try_each(agent)
			api_agents.delete_agent(agent)
		self.assertFalse(frappe.db.exists(DOCTYPE, agent))
		self.assertFalse(frappe.db.exists("Jarvis Routine", {"agent": agent}))
		self.assertFalse(frappe.db.exists("Jarvis Routine Run", {"routine": ["in", routines]}))
		self.assertFalse(frappe.db.exists("Jarvis Agent Setup", {"agent": agent}))


class TestModelOutsideThePool(PracticeCase):
	def test_practice_names_the_model_and_makes_no_run_when_the_pool_does_not_offer_it(self):
		agent = self.made_agent()
		frappe.db.set_value(DOCTYPE, agent, "model_ref", "anthropic/claude-sonnet-5")
		with patch(
			"jarvis.chat.api.chat_picker_models",
			return_value=[{"provider": "openai", "model": "gpt"}],
		):
			with _as(OWNER):
				out = practice.start(agent, self.routines(agent)[0])
		self.assertEqual(out["status"], "error")
		self.assertIn(
			"uses anthropic/claude-sonnet-5, which routines cannot use on this site", out["error"]["message"]
		)
		self.assertIn("Pick another model in the agent's settings", out["error"]["message"])
		self.assertEqual(out["error"]["agent_settings"], agent)
		runner.start.assert_not_called()

	def test_a_blank_model_runs_as_before(self):
		agent = self.made_agent()
		with _as(OWNER):
			out = self.try_each(agent)
		self.assertNotEqual(out["status"], "error")
