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
		self.assertIs(card["on_now"], True)
		self.assertNotIn("was_on", card, "the renderers turn it into 'It is on now' (FA2)")
		self.assertEqual(card["will"][-1], builder.SAVING_SWITCHES_OFF)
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
		self.assertIs(card["on_now"], False)
		self.assertNotIn(builder.SAVING_SWITCHES_OFF, card["will"], "only a routine that is on now")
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

	def test_a_new_routine_card_says_it_is_only_proposed(self):
		card, _sealed, _token = self.parked(
			"save_routine", {"agent": self.agent.name, "title": "Another", "steps": NOTE_STEPS}
		)
		self.assertEqual((card["action"], card["routine"], card["current_title"]), ("propose", "", ""))

	def test_telegram_refuses_a_new_routine_in_words_and_still_checks_an_update(self):
		new = {"agent": self.agent.name, "title": "Another", "steps": NOTE_STEPS}
		with patch.object(telegram_cards, "session_parts", return_value=("acct", "sender")), _as(OWNER):
			with self.assertRaises(PermissionDeniedError) as caught:
				builder.precheck("save_routine", dict(new))
			self.assertIn("saved on its steps page", str(caught.exception))
			# A change to a routine that exists is not a proposal: it goes on to its card.
			self.assertEqual(
				builder.precheck("save_routine", {**new, "routine": self.name})["routine"], self.name
			)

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
		# Something must change (a call that changes nothing parks no card); its own title is kept.
		self.update(routine=other, title="Second", steps=NOTE_STEPS, ask_first=True)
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
		frappe.db.set_value(ROUTINE, self.name, "trigger_type", "state_reached")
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


class TestPartialChangeFromTheMainChat(UpdateCase):
	"""Live 2026-12-07: "Change the Overdue digest routine to run at 10am" in the main chat. The
	model sent ``save_routine`` with an own-chat ``action`` and was sent away; it could not read
	the steps to re-send them. Now ``routine`` plus only what changes parks the update card: the
	server keeps the stored steps, title, trigger settings and ``ask_first`` the call leaves out."""

	def stored(self):
		return frappe.db.get_value(
			ROUTINE,
			self.name,
			["title", "trigger_type", "cron", "timezone", "ask_first", "enabled", "version"],
			as_dict=True,
		)

	def when(self, cron, timezone):
		return builder._when_words({"trigger_type": "schedule", "cron": cron, "timezone": timezone})

	def test_a_schedule_only_change_keeps_the_steps_and_the_days(self):
		before = self.stored()
		steps = self.steps_of(self.name)
		card, sealed, _r = self.update(
			routine=self.name, trigger={"type": "schedule", "cron": "0 10 * * 1-5"}
		)
		after = self.stored()
		self.assertEqual(self.steps_of(self.name), steps, "the steps are kept")
		self.assertEqual(len(sealed["steps"]), len(steps), "the sealed call carries the stored steps")
		self.assertEqual((after.trigger_type, after.cron), ("schedule", "0 10 * * 1-5"))
		self.assertEqual(after.timezone, before.timezone, "a setting the call left out stays")
		self.assertEqual((after.title, after.ask_first), (before.title, before.ask_first))
		self.assertEqual(after.enabled, 0)
		self.assertEqual(after.version, before.version + 1, "how it starts changed")
		self.assertEqual(
			card["diff"],
			[
				{
					"label": "When",
					"from": self.when("0 9 * * 1-5", before.timezone),
					"to": self.when("0 10 * * 1-5", before.timezone),
				}
			],
		)

	def test_a_setting_the_call_clears_is_cleared_at_confirm(self):
		# The merge is for the model's call only: the sealed call is final, so a cleared timezone
		# does not come back from the stored row at the card or at Confirm.
		frappe.db.set_value(ROUTINE, self.name, "timezone", "Asia/Kolkata", update_modified=False)
		card, sealed, _r = self.update(routine=self.name, trigger={"timezone": ""})
		self.assertNotIn("timezone", sealed["trigger"])
		self.assertTrue(card["diff"], "the card shows the change it makes")
		self.assertFalse(self.stored().timezone)
		self.assertEqual(self.stored().cron, "0 9 * * 1-5")

	def test_a_trigger_without_its_type_keeps_the_stored_kind(self):
		self.update(routine=self.name, trigger={"cron": "0 10 * * 1"})
		self.assertEqual((self.stored().trigger_type, self.stored().cron), ("schedule", "0 10 * * 1"))

	def test_a_wrong_day_shows_before_and_after_on_the_card(self):
		tz = self.stored().timezone
		card, _sealed, _token = self.parked(
			"save_routine",
			{"agent": self.agent.name, "routine": self.name, "trigger": {"cron": "0 10 * * *"}},
		)
		self.assertEqual(card["diff"][0]["from"], self.when("0 9 * * 1-5", tz))
		self.assertEqual(card["diff"][0]["to"], self.when("0 10 * * *", tz))
		line = f"When: {card['diff'][0]['from']} → {card['diff'][0]['to']}"
		self.assertIn(line, telegram_cards.self_card_text(card))
		# Wave 31: the diff line only, never a second plain "When:" line.
		self.assertEqual(telegram_cards.self_card_text(card).count("When:"), 1)

	def test_an_ask_first_only_change(self):
		before = self.stored()
		self.assertEqual(before.ask_first, 1)
		steps = self.steps_of(self.name)
		card, _sealed, _r = self.update(routine=self.name, ask_first=False)
		self.assertEqual(
			card["diff"], [{"label": "Changes", "from": "Asks you first", "to": "Runs by itself"}]
		)
		self.assertIs(card["ask_first_off"], True)
		after = self.stored()
		self.assertEqual(self.steps_of(self.name), steps)
		self.assertEqual((after.ask_first, after.cron), (0, before.cron))
		self.assertEqual(after.version, before.version + 1)

	def test_a_title_only_change_keeps_the_version(self):
		before = self.stored()
		card, _sealed, _r = self.update(routine=self.name, title="Quotes")
		self.assertEqual(card["diff"], [{"label": "Title", "from": "Quotation follow-up", "to": "Quotes"}])
		self.assertEqual(self.stored().title, "Quotes")
		self.assertEqual(self.stored().version, before.version, "a title is not what it does")

	def test_by_its_exact_title_and_by_its_id(self):
		self.update(routine="Quotation follow-up", ask_first=False)
		self.assertEqual(self.stored().ask_first, 0)
		self.update(routine=self.name, ask_first=True)
		self.assertEqual(self.stored().ask_first, 1)
		self.assertEqual(frappe.db.count(ROUTINE), 1)

	def test_the_card_shows_changed_steps_and_title(self):
		card, _sealed, _token = self.parked(
			"save_routine",
			{"agent": self.agent.name, "routine": self.name, "title": "Quotes, fixed", "steps": NOTE_STEPS},
		)
		self.assertEqual(
			card["diff"],
			[
				{"label": "Title", "from": "Quotation follow-up", "to": "Quotes, fixed"},
				{"label": "Steps", "from": "3 steps", "to": "1 step"},
			],
		)

	def test_a_routine_that_was_on_is_saved_off(self):
		routine_store.set_enabled(self.name, True, owner=OWNER)
		card, _sealed, _r = self.update(routine=self.name, trigger={"cron": "0 10 * * 1-5"})
		self.assertIs(card["on_now"], True)
		self.assertIn(builder.SAVING_SWITCHES_OFF, card["will"])
		self.assertEqual(self.stored().enabled, 0)

	def test_a_call_that_changes_nothing_parks_no_card(self):
		for extra in ({}, {"title": "Quotation follow-up"}, {"trigger": {"cron": "0 9 * * 1-5"}}):
			with self.subTest(extra=extra):
				message = self.refused(
					"save_routine", {"agent": self.agent.name, "routine": self.name, **extra}
				)
				self.assertEqual(message, builder.NOTHING_CHANGES)

	def test_two_routines_with_the_title_ask_which_one(self):
		twin = frappe.get_doc(
			{
				"doctype": ROUTINE,
				"agent": self.agent.name,
				"title": "Quotation follow-up",
				"routine_owner": OWNER,
				"owner": OWNER,
				"trigger_type": "manual",
			}
		)
		twin.db_insert()
		message = self.refused(
			"save_routine", {"agent": self.agent.name, "routine": "Quotation follow-up", "ask_first": False}
		)
		self.assertTrue(message.startswith("More than one of your routines on this agent"), message)
		self.assertIn(self.name, message)
		self.assertIn(twin.name, message)
		self.assertEqual(self.stored().ask_first, 1, "never a guess")

	def test_another_persons_routine_reads_as_not_found(self):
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
			with self.subTest(ref=ref):
				message = self.refused(
					"save_routine", {"agent": self.agent.name, "routine": ref, "ask_first": True}
				)
				self.assertEqual(message, builder.ROUTINE_NOT_FOUND)
		self.assertIn("propose_agent", builder.ROUTINE_NOT_FOUND)

	def test_propose_with_only_the_routine_returns_it_in_the_form_save_takes(self):
		out = self.tool("propose_routine", agent=self.agent.name, routine="Quotation follow-up")
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["routine"], self.name)
		self.assertEqual(len(out["steps"]), 3)
		self.assertTrue(all({"step", "params", "out", "label"} <= set(s) for s in out["steps"]))
		self.assertEqual((out["trigger"]["type"], out["trigger"]["cron"]), ("schedule", "0 9 * * 1-5"))
		self.assertIs(out["ask_first"], True)
		self.assertIn(builder.SWITCH_ON_MAIN, out["note"])
		# Its answer, sent back with only the cron changed, is a valid update.
		again = self.tool(
			"propose_routine",
			agent=self.agent.name,
			routine=self.name,
			steps=out["steps"],
			trigger={**out["trigger"], "cron": "0 10 * * 1-5"},
		)
		self.assertTrue(again["valid"], again)
		self.assertEqual(len(self.steps_of(self.name)), 3, "propose never writes")


class TestMainChatRefusalsTeachTheRoute(UpdateCase):
	"""Every routine refusal the main chat can hit names the call that works there."""

	def test_each_own_chat_action_teaches_its_main_chat_route(self):
		from jarvis.agents import self_routines

		expected = {
			"schedule": self_routines.MAIN_CHANGE,
			"ask_first": self_routines.MAIN_CHANGE,
			"by_itself": self_routines.MAIN_CHANGE,
			"on": self_routines.MAIN_ON,
			"run": self_routines.MAIN_RUN,
			"off": self_routines.MAIN_OTHER,
			"stop": self_routines.MAIN_OTHER,
			"delete": self_routines.MAIN_OTHER,
			"send_to": self_routines.MAIN_OTHER,
		}
		for action, words in expected.items():
			with self.subTest(action=action):
				message = self.refused(
					"save_routine",
					{
						"action": action,
						"agent": self.agent.name,
						"routine": "Quotation follow-up",
						"trigger": {"type": "schedule", "cron": "0 10 * * 1-5"},
					},
				)
				self.assertEqual(message, words)
		self.assertIn("propose_routine with agent, routine", self_routines.MAIN_CHANGE)
		self.assertIn("save_routine with the same arguments and no action", self_routines.MAIN_CHANGE)
		self.assertIn("try_routine", self_routines.MAIN_RUN)
		self.assertEqual(len(self.steps_of(self.name)), 3)

	def test_switching_on_from_the_main_chat_says_where_to_switch_it_on(self):
		from jarvis.agents import self_routines

		message = self.refused("save_routine", {"action": "on", "routine": self.name})
		self.assertIn("Open the agent, then its Routines, and switch it on.", message)
		self.assertIn("cannot be switched on from the main chat", message)
		self.assertEqual(frappe.db.get_value(ROUTINE, self.name, "enabled"), 0)
		self.assertEqual(
			self_routines.SWITCH_ON_WHERE, "Open the agent, then its Routines, and switch it on."
		)

	def test_the_reads_teach_their_route(self):
		from jarvis.agents import self_routines
		from jarvis.exceptions import MainChatRoutineRefused

		for action, words in (("list", self_routines.MAIN_LIST), ("runs", self_routines.MAIN_RUNS)):
			with self.subTest(action=action), _as(OWNER), self.assertRaises(MainChatRoutineRefused) as caught:
				builder.propose_routine(action=action)
			self.assertEqual(str(caught.exception), words)
		self.assertIn("propose_agent with no details", self_routines.MAIN_LIST)
		# A change action on the read tool teaches the change route, without raising.
		with _as(OWNER):
			out = builder.propose_routine(action="schedule", agent=self.agent.name, routine=self.name)
		self.assertEqual(out["problems"], [self_routines.MAIN_CHANGE])
		# A read action on the save tool names the read call.
		message = self.refused("save_routine", {"action": "list"})
		self.assertEqual(message, self_routines.MAIN_LIST)

	def test_a_missing_agent_names_where_to_find_it(self):
		message = self.refused("save_routine", {"routine": self.name, "ask_first": False})
		self.assertIn("propose_agent with no details", message)

	def test_a_routine_started_another_way_says_where_to_change_it(self):
		frappe.db.set_value(ROUTINE, self.name, "trigger_type", "state_reached")
		message = self.refused(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "ask_first": False}
		)
		self.assertEqual(message, builder.UPDATE_OTHER_TRIGGER)
		self.assertIn("open the agent, then its Routines", message)


class TestWhereToSwitchOn(UpdateCase):
	"""After a save the model offered "say the word and I'll switch it on" and then called the
	own-chat ``on`` action from the main chat. The note now says where it is switched on."""

	def setUp(self):
		super().setUp()
		from jarvis.tools import _own_records

		# A mark left by an earlier test would read as an agent's chat.
		frappe.flags.pop(_own_records.CONFIRM_FLAG, None)

	def test_a_main_chat_save_says_the_person_switches_it_on_in_routines(self):
		out = self.tool("save_routine", agent=self.agent.name, title="Fresh", steps=NOTE_STEPS)
		self.assertEqual(out["note"], f"{builder.SAVED} {builder.SWITCH_ON_MAIN}")
		self.assertIn("Open the agent, then its Routines, and switch it on.", out["note"])
		self.assertNotIn("Offer to switch it on", out["note"])

	def test_a_main_chat_update_says_the_same(self):
		_card, sealed, _token = self.parked(
			"save_routine", {"agent": self.agent.name, "routine": self.name, "ask_first": False}
		)
		out = self.tool("save_routine", **sealed)
		self.assertEqual(out["note"], f"{builder.UPDATED} {builder.SWITCH_ON_MAIN}")
		self.assertEqual(out["enabled"], 0)

	def test_a_confirm_from_an_agent_chat_names_the_on_action(self):
		from jarvis.tools import _own_records

		before = frappe.flags.get(_own_records.CONFIRM_FLAG)
		frappe.flags[_own_records.CONFIRM_FLAG] = True
		try:
			# The body itself (the flag also marks the request for the registry's agent checks).
			with _as(OWNER):
				out = builder.save_routine(agent=self.agent.name, title="Fresh", steps=NOTE_STEPS)
		finally:
			frappe.flags[_own_records.CONFIRM_FLAG] = before
		self.assertEqual(out["note"], f"{builder.SAVED} {builder.SWITCH_ON_HERE}")
