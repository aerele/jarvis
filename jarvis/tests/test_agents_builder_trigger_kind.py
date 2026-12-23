"""The builder writes only the trigger kinds its card can show (security review, finding 1).

``save_routine`` / ``propose_routine`` refuse a ``trigger.type`` of state or app event
(and any unknown text; a web call start is allowed since W48, see ``test_agents_builder_outside``) on a create and on an update, before any card: those are set on the
routine's screen. The three kinds it writes (manual, schedule, document_event) each say on the
card, on web and on Telegram, how the routine starts; a setting of another kind is refused, and
no card line falls back to "runs by hand" for a start it does not know."""

from __future__ import annotations

import frappe

from jarvis.agents import builder, self_routines, telegram_cards
from jarvis.tests import test_agents_builder as base
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_builder_routine_update import NOTE_STEPS, UpdateCase

ROUTINE = "Jarvis Routine"
HOLIDAYS = "AF Builder Holidays"
REFUSED_KINDS = (
	{"type": "state_reached", "event_doctype": "Note", "event_condition": {"title": "Open"}},
	{"type": "on_cancel"},
	{"type": "every_full_moon"},
)


class TestOnlyTheBuilderKinds(UpdateCase):
	def stored(self):
		return frappe.db.get_value(ROUTINE, self.name, ["trigger_type", "modified"], as_dict=True)

	def test_a_create_with_another_kind_is_refused_before_a_card(self):
		for trigger in REFUSED_KINDS:
			with self.subTest(trigger=trigger["type"]):
				message = self.refused(
					"save_routine",
					{"agent": self.agent.name, "title": "Other", "steps": NOTE_STEPS, "trigger": trigger},
				)
				self.assertEqual(message, builder.OTHER_TRIGGER_KIND)
		self.assertEqual(frappe.db.count(ROUTINE), 1, "nothing new is saved")

	def test_an_update_with_another_kind_is_refused_before_a_card(self):
		before = self.stored()
		for trigger in REFUSED_KINDS:
			with self.subTest(trigger=trigger["type"]):
				message = self.refused(
					"save_routine",
					{"agent": self.agent.name, "routine": self.name, "steps": NOTE_STEPS, "trigger": trigger},
				)
				self.assertEqual(message, builder.OTHER_TRIGGER_KIND)
		self.assertEqual(self.stored(), before, "the stored routine is untouched")
		self.assertEqual(len(self.steps_of(self.name)), 3)

	def test_propose_names_the_kinds_it_may_use(self):
		out = self.tool(
			"propose_routine",
			agent=self.agent.name,
			title="Hook",
			steps=NOTE_STEPS,
			trigger={"type": "state_reached", "event_doctype": "Note"},
		)
		self.assertFalse(out["valid"])
		self.assertEqual(out["problems"], [builder.OTHER_TRIGGER_KIND])
		for word in (
			"manual",
			"schedule",
			"document_event",
			"webhook",
			"app_event",
			"routine's screen",
			"how_to.outside_text",
		):
			self.assertIn(word, out["problems"][0])

	def test_a_setting_of_another_kind_is_refused(self):
		message = self.refused(
			"save_routine",
			{
				"agent": self.agent.name,
				"title": "Mixed",
				"steps": NOTE_STEPS,
				"trigger": {"type": "manual", "cron": "0 9 * * *", "event_doctype": "Note"},
			},
		)
		self.assertIn("A manual trigger does not take cron, event_doctype.", message)
		message = self.refused(
			"save_routine",
			{
				"agent": self.agent.name,
				"title": "Mixed",
				"steps": NOTE_STEPS,
				"trigger": {"type": "schedule", "cron": "0 9 * * *", "event_condition": {"title": "x"}},
			},
		)
		self.assertIn("A schedule trigger does not take event_condition.", message)

	def test_settings_the_model_cannot_set_are_refused(self):
		for key in ("trigger_config", "trigger_state", "webhook_id"):
			with self.subTest(key=key):
				message = self.refused(
					"save_routine",
					{
						"agent": self.agent.name,
						"title": "Keys",
						"steps": NOTE_STEPS,
						"trigger": {"type": "manual", key: "x"},
					},
				)
				self.assertIn("not known", message)

	def test_manual_says_so_on_every_surface(self):
		card, sealed, _token = self.parked(
			"save_routine",
			{
				"agent": self.agent.name,
				"title": "By hand",
				"steps": NOTE_STEPS,
				"trigger": {"type": "manual"},
			},
		)
		self.assertEqual(
			(card["trigger"]["type"], card["trigger"]["text"]), ("manual", "Only when the person runs it")
		)
		self.assertIn("When: Only when the person runs it", telegram_cards.self_card_text(card))
		with _as(OWNER):
			self.assertEqual(builder.precheck("save_routine", sealed), sealed)

	def test_a_document_event_card_states_the_event_and_its_condition(self):
		trigger = {
			"type": "document_event",
			"event_doctype": "Note",
			"event": "on_cancel",
			"event_condition": {"title": "Open"},
		}
		card, sealed, _token = self.parked(
			"save_routine",
			{"agent": self.agent.name, "title": "Cancelled", "steps": NOTE_STEPS, "trigger": trigger},
		)
		self.assertEqual(card["trigger"]["type"], "document_event")
		self.assertEqual(card["trigger"]["text"], "When a Note is cancelled")
		text = telegram_cards.self_card_text(card)
		self.assertIn("When: When a Note is cancelled", text)
		self.assertIn("Only if: ", text)
		self.assertIn("title", text)
		with _as(OWNER):
			self.assertEqual(builder.precheck("save_routine", sealed), sealed)

	def test_a_schedule_card_states_its_holidays_and_custom_cron(self):
		if not frappe.db.exists("Holiday List", HOLIDAYS):
			frappe.get_doc(
				{
					"doctype": "Holiday List",
					"holiday_list_name": HOLIDAYS,
					"from_date": "2031-01-01",
					"to_date": "2031-12-31",
					"holidays": [{"holiday_date": "2031-03-10", "description": "Closed"}],
				}
			).insert(ignore_permissions=True)
		self.addCleanup(frappe.db.delete, "Holiday List", {"name": HOLIDAYS})
		self.addCleanup(frappe.db.delete, "Holiday", {"parent": HOLIDAYS})
		trigger = {"type": "schedule", "cron": "0 9 * * 1-3", "skip_holidays": 1, "holiday_list": HOLIDAYS}
		card, _sealed, _token = self.parked(
			"save_routine",
			{"agent": self.agent.name, "title": "Twice", "steps": NOTE_STEPS, "trigger": trigger},
		)
		self.assertEqual(card["trigger"]["type"], "schedule")
		self.assertEqual(card["trigger"]["holidays"], f"Skips the holidays in {HOLIDAYS}")
		text = telegram_cards.self_card_text(card)
		self.assertIn(f"Skips the holidays in {HOLIDAYS}", text)
		self.assertIn(f"Schedule: 0 9 * * 1-3 ({card['trigger']['timezone']})", text)
		self.assertTrue(card["trigger"]["timezone"], "a schedule card always names its zone")

	def test_an_update_from_a_schedule_to_manual_says_both_and_clears_the_schedule(self):
		card, _sealed, _result = self.update(routine=self.name, steps=NOTE_STEPS, trigger={"type": "manual"})
		self.assertEqual(card["before"], "3 steps, Every weekday at 9:00 AM")
		self.assertEqual(card["trigger"]["text"], "Only when the person runs it")
		row = frappe.db.get_value(ROUTINE, self.name, ["trigger_type", "cron"], as_dict=True)
		self.assertEqual(row.trigger_type, "manual")
		self.assertFalse(row.cron)

	def test_an_update_keeps_only_the_stored_kinds_settings(self):
		# A left-over setting of another kind on the stored row is not carried into the update.
		frappe.db.set_value(ROUTINE, self.name, "event_doctype", "Note", update_modified=False)
		_card, sealed, _result = self.update(routine=self.name, steps=NOTE_STEPS)
		self.assertNotIn("event_doctype", sealed["trigger"])
		row = frappe.db.get_value(ROUTINE, self.name, ["trigger_type", "event_doctype"], as_dict=True)
		self.assertEqual((row.trigger_type, row.event_doctype), ("schedule", None))


class TestNoSilentManual(base.BuilderCase):
	def test_when_words_never_says_manual_for_another_kind(self):
		for kind in ("state_reached", "app_event", "on_cancel", "anything"):
			with self.subTest(kind=kind), self.assertRaises(frappe.ValidationError):
				builder._when_words({"trigger_type": kind})
		with self.assertRaises(frappe.ValidationError):
			builder._when_words({"trigger_type": "document_event", "event_doctype": "Note", "event": "x"})
		self.assertEqual(builder._when_words({"trigger_type": "manual"}), "Only when the person runs it")

	def test_record_event_words_match_the_card_for_every_event(self):
		for event in builder.EVENT_WORDS:
			with self.subTest(event=event):
				values = {"trigger_type": "document_event", "event_doctype": "ToDo", "event": event}
				trigger = {"type": "document_event", "event_doctype": "ToDo", "event": event}
				self.assertEqual(self_routines._when(trigger), builder._when_words(values))
		self.assertEqual(
			self_routines._when({"type": "document_event", "event_doctype": "ToDo", "event": "after_insert"}),
			"When a ToDo is created",
		)
		# no record type or an unknown event: the generic line, never a wrong sentence
		self.assertEqual(self_routines._when({"type": "document_event"}), "When a record changes")
		issue = {"type": "document_event", "event_doctype": "Issue", "event": "after_insert"}
		self.assertEqual(self_routines._when(issue), "When an Issue is created")

	def test_own_chat_words_tell_each_stored_start_truthfully(self):
		self.assertEqual(self_routines._when({"type": "manual"}), "Only when run by hand")
		self.assertEqual(self_routines._when({"type": "webhook"}), "When its web address is called")
		for kind in ("state_reached", "app_event", "something_new"):
			with self.subTest(kind=kind):
				words = self_routines._when({"type": kind})
				self.assertNotIn("by hand", words)
				self.assertTrue(words)
		self.assertEqual(self_routines._when({"type": "something_new"}), self_routines.UNKNOWN_START)
