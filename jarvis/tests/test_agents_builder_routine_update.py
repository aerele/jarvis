"""The builder changes an existing routine from the main chat (wave 8): ``propose_routine`` /
``save_routine`` with new steps (or a template) AND ``routine`` (its id, or its exact title on
that agent) update that routine instead of making a second one. Only the person's own routine
on an agent they own; the same sealed confirm card as a create, saying it CHANGES the routine;
the routine keeps its id, run history and web address, and is saved switched off.

Also: a failed "Try it" gives the model the run's own per-item errors (``reasons``)."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents import builder, routine_store, telegram_cards
from jarvis.chat.actions_api import confirm_tool
from jarvis.exceptions import PermissionDeniedError
from jarvis.tests import test_agents_builder as base
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tools.registry import dispatch

ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"
NOTE_STEPS = [{"step": "erp.list", "out": "n", "params": {"doctype": "Note", "fields": ["name"]}}]


class UpdateCase(base.CardCase):
	def setUp(self):
		super().setUp()
		self.agent = self.make_agent(tools_json=base.MAIL_TOOLS, enabled=1)
		self.addCleanup(frappe.db.delete, RUN, {"trigger": "af-update"})
		self.name = self.tool("save_routine", agent=self.agent.name, **base.SALES_ARGS)["routine"]

	def steps_of(self, name):
		return frappe.get_all(
			"Jarvis Routine Step", filters={"parent": name}, pluck="step", order_by="idx asc"
		)

	def update(self, **args):
		"""Park the update through the real gate, confirm it, return ``(card, sealed, result)``."""
		card, sealed, token = self.parked("save_routine", {"agent": self.agent.name, **args})
		with _as(OWNER):
			result = confirm_tool(token)
		self.assertTrue(result["ok"], result)
		return card, sealed, result


class TestUpdateFromTheMainChat(UpdateCase):
	def test_update_by_id_changes_that_routine_and_keeps_its_title_and_schedule(self):
		_card, sealed, _r = self.update(routine=self.name, steps=NOTE_STEPS)
		self.assertEqual(frappe.db.count(ROUTINE), 1, "no second routine")
		self.assertEqual(self.steps_of(self.name), ["erp.list"])
		row = frappe.db.get_value(ROUTINE, self.name, ["title", "cron", "trigger_type"], as_dict=True)
		self.assertEqual(
			(row.title, row.trigger_type, row.cron), ("Quotation follow-up", "schedule", "0 9 * * 1-5")
		)
		# The sealed call names the routine by id (never a title) and its state as checked.
		self.assertEqual(sealed["routine"], self.name)
		self.assertTrue(sealed["seen"])

	def test_the_result_says_updated_with_the_title_for_the_receipt(self):
		_card, sealed, _token = self.parked(
			"save_routine",
			{"agent": self.agent.name, "routine": self.name, "title": "Quotes, fixed", "steps": NOTE_STEPS},
		)
		out = self.tool("save_routine", **sealed)
		self.assertEqual((out["updated"], out["title"], out["routine"]), (True, "Quotes, fixed", self.name))
		new = self.tool("save_routine", agent=self.agent.name, title="Fresh", steps=NOTE_STEPS)
		self.assertEqual((new["updated"], new["title"]), (False, "Fresh"))

	def test_update_by_its_exact_title(self):
		self.update(routine="Quotation follow-up", steps=NOTE_STEPS)
		self.assertEqual(frappe.db.count(ROUTINE), 1)
		self.assertEqual(self.steps_of(self.name), ["erp.list"])

	def test_propose_says_it_changes_the_routine_and_saves_nothing(self):
		out = self.tool("propose_routine", agent=self.agent.name, routine=self.name, steps=NOTE_STEPS)
		self.assertTrue(out["valid"], out)
		self.assertEqual((out["routine"], out["current_title"]), (self.name, "Quotation follow-up"))
		self.assertIn("changes the routine Quotation follow-up", out["note"])
		self.assertEqual(len(self.steps_of(self.name)), 3, "propose never writes")

	def test_id_run_history_and_web_address_are_kept(self):
		frappe.db.set_value(ROUTINE, self.name, "webhook_id", "af-wh-1", update_modified=False)
		run = frappe.get_doc(
			{
				"doctype": RUN,
				"routine": self.name,
				"run_user": OWNER,
				"status": "completed",
				"trigger": "af-update",
			}
		)
		run.db_insert()
		self.update(routine=self.name, steps=NOTE_STEPS)
		self.assertEqual(frappe.db.get_value(RUN, run.name, "routine"), self.name)
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "webhook_id"), "af-wh-1")

	def test_an_updated_routine_that_was_on_is_saved_off(self):
		routine_store.set_enabled(self.name, True, owner=OWNER)
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 1)
		card, _sealed, _result = self.update(routine=self.name, steps=NOTE_STEPS)
		self.assertIs(card["was_on"], True)
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 0)

	def test_the_card_says_it_changes_the_routine_and_what_it_was(self):
		card, sealed, _token = self.parked(
			"save_routine",
			{"agent": self.agent.name, "routine": self.name, "title": "Quotes, fixed", "steps": NOTE_STEPS},
		)
		self.assertEqual(card["kind"], "routine")
		self.assertNotIn("draft", card, "a `draft` key turns it into a document draft card")
		self.assertEqual((card["action"], card["routine"]), ("update", self.name))
		self.assertEqual((card["current_title"], card["title"]), ("Quotation follow-up", "Quotes, fixed"))
		self.assertEqual(card["before"], "3 steps, Every weekday at 9:00 AM")
		self.assertIs(card["was_on"], False)
		self.assertIs(card["enabled"], False)
		self.assertEqual(len(card["steps"]), 1)
		# The summary is built in the person's own request (the park and the resync): only the
		# routine's owner learns its stored title from its id, so read it as the owner.
		with _as(OWNER):
			line = builder.describe_save("save_routine", sealed)
		self.assertIn("Change routine Quotation follow-up, renamed to Quotes, fixed with 1 steps", line)
		self.assertNotIn("Quotation follow-up", builder.describe_save("save_routine", sealed))
		# The sealed call is a fixed point while the routine is unchanged.
		with _as(OWNER):
			self.assertEqual(builder.precheck("save_routine", sealed), sealed)
		self.assertEqual(len(self.steps_of(self.name)), 3, "nothing is written before Confirm")

	def test_a_create_card_says_create(self):
		card, _sealed, _token = self.parked(
			"save_routine", {"agent": self.agent.name, "title": "Another", "steps": NOTE_STEPS}
		)
		self.assertEqual((card["action"], card["routine"], card["current_title"]), ("create", "", ""))

	def test_a_bad_new_step_is_refused_before_any_card(self):
		message = self.refused(
			"save_routine",
			{"agent": self.agent.name, "routine": self.name, "steps": [{"step": "erp.nuke", "params": {}}]},
		)
		self.assertIn("unknown step type", message)
		self.assertEqual(len(self.steps_of(self.name)), 3)

	def test_a_title_of_another_routine_is_refused_its_own_title_is_fine(self):
		other = self.tool("save_routine", agent=self.agent.name, title="Second", steps=NOTE_STEPS)["routine"]
		message = self.refused(
			"save_routine",
			{"agent": self.agent.name, "routine": other, "title": "Quotation follow-up", "steps": NOTE_STEPS},
		)
		self.assertIn("already have a routine with this title", message)
		self.update(routine=other, title="Second", steps=NOTE_STEPS)
		self.assertEqual(frappe.db.get_value(ROUTINE, other, "title"), "Second")

	def test_a_routine_of_another_agent_is_refused(self):
		second = self.make_agent(tools_json=base.MAIL_TOOLS, enabled=1, agent_name="Second agent")
		message = self.refused(
			"save_routine", {"agent": second.name, "routine": self.name, "steps": NOTE_STEPS}
		)
		self.assertEqual(message, builder.ROUTINE_NOT_FOUND)
		self.assertEqual(len(self.steps_of(self.name)), 3)

	def test_another_persons_routine_is_refused_with_the_same_words(self):
		# Another person's routine row on the owner's own agent.
		theirs = frappe.get_doc(
			{
				"doctype": ROUTINE,
				"agent": self.agent.name,
				"title": "Theirs",
				"routine_owner": OTHER,
				"owner": OTHER,
				"trigger_type": "manual",
			}
		)
		theirs.db_insert()
		for ref in (theirs.name, "Theirs", "no-such-routine"):
			message = self.refused(
				"save_routine", {"agent": self.agent.name, "routine": ref, "steps": NOTE_STEPS}
			)
			self.assertEqual(message, builder.ROUTINE_NOT_FOUND, ref)
		# The other person cannot reach the owner's routine through the owner's private agent.
		self.refused(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS}, user=OTHER
		)
		self.assertEqual(len(self.steps_of(self.name)), 3)

	def test_a_routine_changed_after_its_card_is_not_written(self):
		_card, _sealed, token = self.parked(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS}
		)
		frappe.db.set_value(ROUTINE, self.name, "ask_first", 0)  # a change after the card
		with _as(OWNER):
			result = confirm_tool(token)
		self.assertIn("changed after the card", json.dumps(result, default=str))
		self.assertEqual(len(self.steps_of(self.name)), 3)

	def test_the_save_body_never_updates_without_the_sealed_state(self):
		with _as(OWNER), self.assertRaises(PermissionDeniedError):
			dispatch("save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS})
		self.assertEqual(len(self.steps_of(self.name)), 3)

	def test_a_routine_started_another_way_is_not_changed_here(self):
		frappe.db.set_value(ROUTINE, self.name, "trigger_type", "webhook")
		message = self.refused(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS}
		)
		self.assertEqual(message, builder.UPDATE_OTHER_TRIGGER)

	def test_a_routine_with_a_run_in_progress_is_not_changed(self):
		frappe.get_doc(
			{
				"doctype": RUN,
				"routine": self.name,
				"run_user": OWNER,
				"status": "running",
				"trigger": "af-update",
			}
		).db_insert()
		message = self.refused(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS}
		)
		self.assertEqual(message, routine_store.IN_PROGRESS)


class TestAskFirstTurnedOff(UpdateCase):
	"""An update that turns "ask first" off says so on every surface (security review, finding 2)."""

	def test_the_card_the_telegram_text_and_the_summary_say_it_stops_asking(self):
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "ask_first"), 1)
		card, sealed, _token = self.parked(
			"save_routine",
			{"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS, "ask_first": False},
		)
		self.assertIs(card["ask_first_off"], True, "shown even when the new steps only read")
		self.assertEqual(
			builder.ASK_FIRST_OFF,
			"It asks you first now. After this change it runs by itself. "
			"Each run writes exactly what its steps say, with no question.",
		)
		self.assertIn(builder.ASK_FIRST_OFF, telegram_cards.self_card_text(card))
		with _as(OWNER):
			line = builder.describe_save("save_routine", sealed)
		self.assertIn("no longer asks you before changes", line)

	def test_an_update_that_keeps_ask_first_does_not_warn(self):
		card, sealed, _token = self.parked(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS}
		)
		self.assertIs(card["ask_first_off"], False)
		self.assertNotIn(builder.ASK_FIRST_OFF, telegram_cards.self_card_text(card))
		with _as(OWNER):
			line = builder.describe_save("save_routine", sealed)
		self.assertNotIn("no longer asks", line)
		self.assertIn("asks you before changes", line)

	def test_a_create_never_warns(self):
		card, _sealed, _token = self.parked(
			"save_routine",
			{"agent": self.agent.name, "title": "New", "steps": NOTE_STEPS, "ask_first": False},
		)
		self.assertIs(card["ask_first_off"], False)


class TestOneLockedWrite(UpdateCase):
	"""The update is one write with the row locked (security review, finding 3)."""

	def test_a_routine_switched_on_after_its_card_is_refused(self):
		_card, _sealed, token = self.parked(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS}
		)
		routine_store.set_enabled(self.name, True, owner=OWNER)  # moves `modified`
		with _as(OWNER):
			result = confirm_tool(token)
		self.assertIn(routine_store.CHANGED, json.dumps(result, default=str))
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 1)
		self.assertEqual(len(self.steps_of(self.name)), 3, "the new steps are not saved on")

	def test_the_store_checks_the_sealed_state_under_the_lock(self):
		# The builder's own check runs earlier; this is the one made with the row locked.
		with self.assertRaisesRegex(frappe.ValidationError, "changed after the card"):
			routine_store.save_routine(
				{"title": "Moved"},
				owner=OWNER,
				name=self.name,
				seen="2000-01-01 00:00:00",
				switch_off=True,
			)
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "title"), "Quotation follow-up")

	def test_an_update_of_a_routine_that_was_on_is_one_save_that_ends_off(self):
		from jarvis.jarvis.doctype.jarvis_routine.jarvis_routine import JarvisRoutine

		routine_store.set_enabled(self.name, True, owner=OWNER)
		_card, _sealed, token = self.parked(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS}
		)
		with (
			patch.object(routine_store, "set_enabled", wraps=routine_store.set_enabled) as switch,
			patch.object(JarvisRoutine, "save", autospec=True, side_effect=JarvisRoutine.save) as save,
			_as(OWNER),
		):
			result = confirm_tool(token)
		self.assertTrue(result["ok"], result)
		switch.assert_not_called()
		self.assertEqual(save.call_count, 1, "the steps and enabled = 0 in one save")
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 0)
		self.assertEqual(self.steps_of(self.name), ["erp.list"])


class TestTryReasons(base.BuilderCase):
	def test_reasons_are_the_errors_only_short_and_at_most_five(self):
		exceptions = [
			{
				"step_no": 2,
				"item": 0,
				"input": {"customer": "Secret Co"},
				"errors": ["output does not match any input item"],
			},
			{
				"step_no": 2,
				"item": 1,
				"input": {"customer": "Secret Co"},
				"errors": ["output does not match any input item"],
			},
			{"step_no": 3, "item": 0, "errors": ["x" * 400]},
			{"step_no": 4, "code": "changed", "errors": "one line"},
			*({"step_no": 5, "errors": [f"e{i}"]} for i in range(6)),
		]
		lines = builder._try_reasons(exceptions)
		self.assertEqual(len(lines), builder.MAX_TRY_REASONS)
		self.assertEqual(lines[0], "Step 2: output does not match any input item", "the same line once")
		self.assertLessEqual(max(len(line) for line in lines), builder.TRY_REASON)
		self.assertEqual(lines[2], "Step 4: one line")
		self.assertNotIn("Secret Co", json.dumps(lines), "never an item's values")
		self.assertEqual(builder._try_reasons(None), [])

	def test_the_failed_note_says_to_save_again_with_this_routine(self):
		note = builder.TRY_FAILED.format("r-1")
		self.assertIn("save_routine", note)
		self.assertIn("routine=r-1", note)
		self.assertNotIn("\u2014", note)


class TestRoutineUpdateGuide(base.BuilderCase):
	def test_the_guide_names_the_update_and_stays_under_its_cap(self):
		guide = builder.guide_text()
		self.assertLess(len(guide), 8000)
		self.assertIn("save again with `routine=", guide)
