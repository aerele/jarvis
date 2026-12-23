"""The "Try it" rule (the owner's decision of 2026-12-23): a routine that acts by itself (a write
step and "Ask me first" off) switches on only after one try of what it does now was marked right.
Checked by the routine's own save (``practice.switch_on_refusal``), so on every switch-on path."""

from __future__ import annotations

import json
import re
from unittest.mock import patch

import frappe

from jarvis.agents import api_agents, api_routines, routine_store, self_routines
from jarvis.agents.creation import practice
from jarvis.tests import test_agents_self_routines as sr
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as

ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"
REFUSED = re.escape(practice.TRY_FIRST)


def _step(n, step, params, out):
	return {"step_no": n, "step": step, "params_json": json.dumps(params), "out": out, "label": f"Step {n}"}


READ = _step(1, "erp.list", {"doctype": "ToDo", "fields": ["name", "description"], "limit": 5}, "todos")
WRITE = _step(
	2, "erp.create_draft", {"doctype": "ToDo", "values_from": "todos", "fields": ["description"]}, "made"
)
WRITE_AGAIN = _step(
	3, "erp.create_draft", {"doctype": "ToDo", "values_from": "todos", "fields": ["description"]}, "again"
)


class TryRuleCase(sr.SelfRoutineCase):
	def acting(self, title="Acts alone", agent=None, **values) -> str:
		return self.routine(OWNER, title, agent=agent, steps=[READ, WRITE], **values)

	def tried(self, routine: str, user=OWNER) -> str:
		"""``user`` tries her routine from her screen and the try ends."""
		with _as(user):
			run = api_routines.try_routine(routine)["data"]["name"]
		frappe.db.set_value(RUN, run, "status", "completed")
		return run

	def tried_right(self, routine: str, user=OWNER) -> str:
		"""The owner tries it from her screen, the try ends, and she marks it right."""
		run = self.tried(routine, user)
		with _as(user):
			api_routines.mark_try(routine, run, "right")
		return run

	def switch_on(self, routine: str) -> dict:
		with _as(OWNER):
			return api_routines.set_routine_enabled(routine, 1)["data"]


class TestEverySwitchOnPath(TryRuleCase):
	def test_an_untried_routine_that_acts_by_itself_is_refused_on_every_path(self):
		"""Each path that can switch a routine on must meet the rule, not only the panel."""
		name = self.acting()

		def chat_tool():
			conv = self.thread()
			r, token, _card = self.call("save_routine", {"action": "on", "routine": name}, conv=conv)
			self.assertIsNone(token, "no card is parked for a switch-on the rule refuses")
			raise frappe.ValidationError((r.get("error") or {}).get("message") or json.dumps(r))

		def card_confirm():
			# a card parked before the rule (or a stale one) is checked again at Confirm
			seen = str(frappe.db.get_value(ROUTINE, name, "modified"))
			with _as(OWNER):
				self_routines.apply({"action": "on", "routine": name, "agent": self.agent.name, "seen": seen})

		paths = {
			"panel and routine page switch": lambda: self.switch_on(name),
			"agent's chat tool": chat_tool,
			"agent's card confirm": card_confirm,
			"Telegram turn back on (routine_store.set_enabled)": lambda: routine_store.set_enabled(
				name, True, owner=OWNER
			),
		}
		for label, call in paths.items():
			with self.subTest(path=label):
				with self.assertRaisesRegex(frappe.ValidationError, REFUSED):
					call()
				self.assertEqual(frappe.db.get_value(ROUTINE, name, "enabled"), 0)

	def test_a_read_only_and_an_ask_first_routine_switch_on_with_no_try(self):
		"""The try is offered, not required, for a routine that never changes anything on its own."""
		asks = self.acting("Asks first", ask_first=1)
		for name in (self.mine, asks):
			with self.subTest(routine=name):
				self.assertEqual(self.switch_on(name)["enabled"], 1)


class TestAPassAndItsVersion(TryRuleCase):
	def test_right_lets_it_on_a_rename_keeps_it_and_a_new_write_needs_a_new_try(self):
		"""A mark counts for what was tried: a new title keeps it, a changed write does not."""
		name = self.acting()
		with self.assertRaisesRegex(frappe.ValidationError, REFUSED):
			self.switch_on(name)
		self.tried_right(name)
		routine_store.save_routine({"title": "Acts alone, renamed"}, owner=OWNER, name=name)
		self.assertEqual(self.switch_on(name)["try"], {"must": False, "tried": True, "right": True})
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "enabled"), 1)
		routine_store.save_routine(
			{"steps": [READ, WRITE, WRITE_AGAIN]}, owner=OWNER, name=name, switch_off=True
		)
		with self.assertRaisesRegex(frappe.ValidationError, REFUSED):
			self.switch_on(name)

	def test_an_on_routine_is_made_to_act_by_itself_only_after_a_try_marked_right(self):
		"""Ask me first going off on a routine that is on would skip the rule; a passed try opens it."""
		name = self.acting("Asks then not", ask_first=1)
		self.switch_on(name)
		with self.assertRaisesRegex(frappe.ValidationError, REFUSED):
			routine_store.save_routine({"ask_first": 0}, owner=OWNER, name=name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "ask_first"), 1)
		# after a try of what it writes marked right, the same change goes through and it stays on
		self.tried_right(name)
		routine_store.save_routine({"ask_first": 0}, owner=OWNER, name=name)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, ["ask_first", "enabled"]), (0, 1))


class TestDraftAndGoLive(TryRuleCase):
	def setUp(self):
		super().setUp()
		self.draft = self.level_agent(sr.CHANGE, is_draft=1)

	def include(self, name):
		with _as(OWNER):
			return api_routines.set_routine_enabled(name, 1)["data"]

	def test_go_live_leaves_an_acting_routine_off_when_its_steps_changed_after_right(self):
		"""Including a draft's routine is never refused; go live starts only what was tried as it is."""
		kept = self.acting("Tried as is", agent=self.draft.name)
		edited = self.acting("Edited after", agent=self.draft.name)
		for name in (kept, edited):
			self.assertEqual(self.include(name)["practice"], {"included": True})
			self.tried_right(name)
		routine_store.save_routine({"steps": [READ, WRITE, WRITE_AGAIN]}, owner=OWNER, name=edited)
		with _as(OWNER):
			api_agents.take_live(self.draft.name)
		self.assertEqual(frappe.db.get_value(ROUTINE, kept, "enabled"), 1)
		self.assertEqual(frappe.db.get_value(ROUTINE, edited, "enabled"), 0)

	def test_trying_one_routine_runs_only_that_one(self):
		"""A try of one routine must not run, or clear the marks of, the agent's other routines."""
		first = self.acting("First", agent=self.draft.name)
		second = self.acting("Second", agent=self.draft.name)
		for name in (first, second):
			self.include(name)
		self.tried_right(second)
		with _as(OWNER), patch("jarvis.agents.runner.start", return_value="RUN-ONE") as start:
			practice.start(self.draft.name, first)
		self.assertEqual([c.args[0] for c in start.call_args_list], [first])
		items = {
			i["routine"]: i
			for i in json.loads(frappe.db.get_value(DOCTYPE, self.draft.name, "practice_json"))["routines"]
		}
		self.assertEqual((items[first]["run"], items[second]["verdict"]), ("RUN-ONE", "right"))


class TestTriesStayWithTheirOwner(TryRuleCase):
	def test_on_a_shared_agent_nobody_marks_reads_or_switches_on_another_persons_routine(self):
		"""The agent's list holds the tries of everyone it is shared with: the agent's owner must not
		see or mark a sharer's try, and nobody passes the rule with another person's run."""
		mine = self.acting("Owner's own")
		run_a = self.tried(mine)
		theirs = self.routine(OTHER, "Sharer's own", steps=[READ, WRITE])
		self.tried_right(theirs, OTHER)
		with _as(OTHER):
			with self.assertRaises(frappe.PermissionError):
				api_routines.mark_try(mine, run_a, "right")
			with self.assertRaisesRegex(frappe.ValidationError, "not a try of this routine"):
				api_routines.mark_try(theirs, run_a, "right")
			with self.assertRaises(frappe.PermissionError):
				api_routines.set_routine_enabled(mine, 1)
		frappe.db.set_value(DOCTYPE, self.agent.name, "needs_practice", 1)
		with _as(OWNER):
			shown = {r["routine"] for r in practice.report(self.agent.name)["routines"]}
			self.assertNotIn(theirs, shown)
			for call in (
				lambda: practice.mark(self.agent.name, theirs, "wrong"),
				lambda: practice.start(self.agent.name, theirs),
				lambda: practice.turn_off(self.agent.name, theirs),
			):
				with self.assertRaises(frappe.PermissionError):
					call()
		items = {
			i["routine"]: i
			for i in json.loads(frappe.db.get_value(DOCTYPE, self.agent.name, "practice_json"))["routines"]
		}
		self.assertEqual(items[theirs]["verdict"], "right")
