"""W48: the chat builder can make the routine that follows text from outside (a mail, a web form,
a message): a web call start, a think step with ``found_in_text`` over ``context.data``, the
match calculations, then a draft behind a card.

Live 2026-12-07 the builder model built a mailbox check, said the agent may not handle e-mail, and
asked the person to make the routine by hand. Now:

* ``propose_routine`` with no steps hands over the exact trigger and steps (``outside_text``);
* a web call start is written with NO secret and saved off, and the answer says where the address is;
* a refusal names the next call (``app_step_guide.POINTER`` / ``NO_MAIL``);
* the person can find the "no question" answer (``apps_by_itself``), which only the agent's own chat has.

Nothing here commits. A routine made here is rolled back with the test."""

from __future__ import annotations

import json
from copy import deepcopy

import frappe

from jarvis.agents import app_step_guide, builder, self_routines
from jarvis.tests import test_agents_builder as base
from jarvis.tests.test_agents_builder_routine_update import NOTE_STEPS

ROUTINE = "Jarvis Routine"
TOOLS = '["get_list", "create_doc"]'
TITLE = "Order mail to draft"


class OutsideCase(base.CardCase):
	def setUp(self):
		super().setUp()
		self.agent = self.make_agent(tools_json=TOOLS, enabled=1)

	def spec(self, **over) -> dict:
		return {
			"agent": self.agent.name,
			"title": TITLE,
			"trigger": deepcopy(app_step_guide.TRIGGER),
			"steps": deepcopy(app_step_guide.STEPS),
			"ask_first": True,
			**over,
		}

	def save(self, **over) -> dict:
		"""The save of a call the gate sealed, as the person's confirm runs it."""
		_card, sealed, _token = self.parked("save_routine", self.spec(**over))
		return self.tool("save_routine", **sealed)


class TestTheGuideReachesTheModel(OutsideCase):
	def test_propose_with_no_steps_hands_over_the_pattern(self):
		out = self.tool("propose_routine", agent=self.agent.name)
		self.assertFalse(out["valid"])
		guide = out["how_to"]["outside_text"]
		text = json.dumps(guide)
		for words in (
			"found_in_text",
			"match_customer",
			"match_supplier",
			"match_rows_to_items",
			"erp.create_draft",
			"context.data",
			"webhook",
			"apps_by_itself",
			"Never say the agent may not handle e-mail",
		):
			with self.subTest(words=words):
				self.assertIn(words, text)
		self.assertEqual(guide["steps"], app_step_guide.STEPS)
		self.assertIn("webhook", out["how_to"]["trigger"])

	def test_the_guide_sales_order_has_a_delivery_date(self):
		# Live run 2026-12-07: an approved draft failed "Please enter Delivery Date".
		(draft,) = [s for s in app_step_guide.STEPS if s["step"] == "erp.create_draft"]
		self.assertEqual(draft["params"]["defaults"], {"delivery_date": "{{today+7}}"})
		self.assertIn("schedule_date", app_step_guide.GUIDE["rules"])

	def test_the_guide_never_sends_the_person_to_the_agents_page(self):
		self.assertNotIn("Agents page", json.dumps(builder.routine_guide()))
		self.assertNotIn("Agents page", builder.OTHER_TRIGGER_KIND)

	def test_the_agent_builder_skill_points_to_it_and_stays_small(self):
		guide = builder.guide_text()
		self.assertIn("outside_text", guide)
		self.assertLess(len(guide), 8000)

	def test_the_steps_in_the_guide_are_saved_with_a_web_call_and_with_a_manual_start(self):
		for trigger in (app_step_guide.TRIGGER, {"type": "manual"}):
			with self.subTest(kind=trigger["type"]):
				out = self.tool("propose_routine", **self.spec(trigger=trigger, title=f"T {trigger['type']}"))
				self.assertTrue(out["valid"], out)
				self.assertEqual(len(out["steps"]), 4)


class TestAWebCallRoutine(OutsideCase):
	def test_propose_says_where_the_address_is_and_that_it_asks_first(self):
		out = self.tool("propose_routine", **self.spec())
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["when"], "When a web call arrives (it sends: sender, subject, body)")
		self.assertEqual(out["trigger"]["type"], "webhook")
		self.assertEqual(out["trigger"]["fields"], app_step_guide.FIELDS)
		self.assertIn("How it starts", out["note"])
		self.assertIn("web address", out["note"])
		self.assertIn("apps_by_itself", out["note"])
		self.assertEqual(frappe.db.count(ROUTINE), 0, "propose never writes")

	def test_the_card_says_a_web_call_starts_it(self):
		card, sealed, _token = self.parked("save_routine", self.spec())
		self.assertEqual(card["trigger"]["type"], "webhook")
		self.assertIn("web call", card["trigger"]["text"])
		self.assertEqual(sealed["trigger"]["type"], "webhook")
		self.assertEqual(sealed["trigger"]["fields"], app_step_guide.FIELDS, "the seal keeps the field names")

	def test_it_is_saved_off_with_the_fields_and_no_secret(self):
		out = self.save()
		self.assertEqual(out["enabled"], 0)
		self.assertIn("How it starts", out["note"])
		row = frappe.db.get_value(
			ROUTINE,
			out["name"],
			["trigger_type", "trigger_config", "enabled", "webhook_id", "webhook_secret_hash"],
			as_dict=True,
		)
		self.assertEqual(row.trigger_type, "webhook")
		self.assertEqual(json.loads(row.trigger_config), {"fields": app_step_guide.FIELDS})
		self.assertEqual(row.enabled, 0)
		self.assertFalse(row.webhook_id or row.webhook_secret_hash, "the secret is made on the screen")

	def test_a_manual_start_saves_the_same_steps_for_an_app_message(self):
		out = self.save(trigger={"type": "manual"})
		row = frappe.db.get_value(ROUTINE, out["name"], ["trigger_type", "trigger_config"], as_dict=True)
		self.assertEqual(row.trigger_type, "manual")
		self.assertFalse(row.trigger_config)
		self.assertIn("asks the person first", out["note"])

	def test_a_web_call_start_without_fields_is_refused_with_the_retry(self):
		message = self.refused("save_routine", self.spec(trigger={"type": "webhook"}))
		self.assertEqual(message, app_step_guide.NO_FIELDS)
		self.assertIn("{type: 'webhook', fields:", message)

	def test_a_bad_field_name_is_refused(self):
		for fields in (["a b"], [5], "body", ["x"] * 21):
			with self.subTest(fields=fields):
				out = self.tool("propose_routine", **self.spec(trigger={"type": "webhook", "fields": fields}))
				self.assertFalse(out["valid"], out)
		out = self.tool("propose_routine", **self.spec(trigger={"type": "manual", "fields": ["body"]}))
		self.assertIn("A manual trigger does not take fields", out["problems"][0])

	def test_a_routine_is_never_changed_into_a_web_call_nor_a_web_call_into_another_kind(self):
		# BO4: a web call routine's steps CAN be changed (test_agents_builder_order); its KIND cannot,
		# in either direction, because its secret is made and cleared on the routine's screen.
		name = self.tool(
			"save_routine", **self.parked("save_routine", self.spec(trigger={"type": "manual"}))[1]
		)["routine"]
		message = self.refused(
			"save_routine",
			{"agent": self.agent.name, "routine": name, "trigger": deepcopy(app_step_guide.TRIGGER)},
		)
		self.assertEqual(message, builder.UPDATE_TO_WEBHOOK)
		hook = self.save(title="Another hook")["routine"]
		message = self.refused(
			"save_routine", {"agent": self.agent.name, "routine": hook, "trigger": {"type": "manual"}}
		)
		self.assertEqual(message, builder.UPDATE_FROM_WEBHOOK)

	def test_a_change_the_web_call_may_not_make_is_still_refused(self):
		steps = deepcopy(app_step_guide.STEPS)
		steps[-1] = {
			"step": "erp.update",
			"params": {"doctype": "Sales Order", "values_from": "matched", "name_from": "x", "fields": ["a"]},
		}
		out = self.tool("propose_routine", **self.spec(steps=steps))
		self.assertFalse(out["valid"], out)


class TestRefusalsNameTheNextCall(OutsideCase):
	def test_a_lookup_fed_by_a_think_step_without_the_check_points_to_the_pattern(self):
		steps = deepcopy(app_step_guide.STEPS)
		steps[0]["params"]["validators"] = []
		out = self.tool("propose_routine", **self.spec(steps=steps))
		self.assertFalse(out["valid"])
		self.assertIn(app_step_guide.POINTER, out["problems"][0])
		self.assertIn("propose_routine with no steps", out["problems"][0])

	def test_a_mail_routine_on_an_agent_that_cannot_send_mail_points_to_the_web_call(self):
		reader = self.make_agent(tools_json='["get_list"]', enabled=1, agent_name="No mail")
		out = self.tool("propose_routine", agent=reader.name, **base.SALES_ARGS)
		self.assertFalse(out["valid"])
		self.assertIn("send_email", out["problems"][0])
		self.assertTrue(out["problems"][0].endswith(app_step_guide.NO_MAIL), out["problems"])
		for words in ("web call", "how_to.outside_text", "propose_routine with no steps"):
			self.assertIn(words, app_step_guide.NO_MAIL)

	def test_a_refusal_that_has_nothing_to_do_with_outside_text_is_left_as_it_is(self):
		self.assertEqual(app_step_guide.hint_for("Step 2 uses an unknown step type: x."), "")
		# A calculation's inputs or settings: only the text matches belong to this pattern.
		self.assertEqual(app_step_guide.hint_for("Step 2: the calculation days_late has no setting x."), "")
		self.assertTrue(app_step_guide.hint_for("Step 2: the calculation match_customer has no setting x."))
		self.assertEqual(app_step_guide.refusal_for("Plain.", None), "Plain.")

	def test_the_other_start_kinds_are_refused_with_the_call_that_works(self):
		out = self.tool("propose_routine", **self.spec(trigger={"type": "state_reached"}))
		self.assertEqual(out["problems"], [builder.OTHER_TRIGGER_KIND])
		self.assertIn("how_to.outside_text", builder.OTHER_TRIGGER_KIND)


class TestNoQuestionIsFindable(OutsideCase):
	def test_the_main_chat_says_where_to_ask_for_it(self):
		name = self.save(trigger={"type": "manual"})["routine"]
		message = self.refused(
			"save_routine", {"action": "apps_by_itself", "agent": self.agent.name, "routine": name}
		)
		self.assertEqual(message, self_routines.MAIN_APPS_BY_ITSELF)
		self.assertIn("open the agent", message)

	def test_the_guide_says_when_to_offer_it_and_who_answers(self):
		text = app_step_guide.GUIDE["by_itself"]
		for words in ("only when the person asks for no", "apps_by_itself", "own chat"):
			self.assertIn(words, text)

	def test_the_plain_routine_gets_no_outside_note(self):
		out = self.tool("propose_routine", **self.spec(trigger={"type": "manual"}, steps=NOTE_STEPS))
		self.assertTrue(out["valid"], out)
		self.assertNotIn("apps_by_itself", out["note"])
		self.assertNotIn("How it starts", out["note"])


class TestACleanCheckSaysSaveNow(OutsideCase):
	"""Live demo 3 (2026-12-07): after the design the model described the card in words and needed
	a second turn ("please save it"). A clean check now says: save in this turn."""

	NEXT = (
		"Now call save_routine with the same arguments. It shows the person the real card. Do not "
		"describe the card in words."
	)

	def test_a_clean_propose_carries_the_next_note(self):
		out = self.tool("propose_routine", **self.spec())
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["next"], self.NEXT)
		self.assertEqual(builder.SAVE_NEXT, self.NEXT)

	def test_an_update_check_carries_it_too(self):
		plain = {"trigger": {"type": "manual"}, "steps": NOTE_STEPS}
		name = self.save(**plain)["routine"]
		out = self.tool("propose_routine", **self.spec(routine=name, title="Changed title", **plain))
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["next"], self.NEXT)

	def test_a_read_of_one_routine_has_no_next_note(self):
		# propose_routine with only the routine shows it as it is; saving that would card a no-change
		# update that switches the routine off.
		plain = {"trigger": {"type": "manual"}, "steps": NOTE_STEPS}
		name = self.save(**plain)["routine"]
		out = self.tool("propose_routine", agent=self.agent.name, routine=name)
		self.assertTrue(out["valid"], out)
		self.assertNotIn("next", out)

	def test_an_answer_with_errors_has_no_next_note(self):
		steps = deepcopy(app_step_guide.STEPS)
		steps[0]["params"]["validators"] = []
		refused = self.tool("propose_routine", **self.spec(steps=steps))
		self.assertFalse(refused["valid"])
		self.assertNotIn("next", refused)
		no_steps = self.tool("propose_routine", agent=self.agent.name)
		self.assertFalse(no_steps["valid"])
		self.assertNotIn("next", no_steps)


APP_START = {"type": "app_event", "app": "gmail", "action": "list_messages", "args": {"q": "is:unread"}}


class TestAppStartFromChat(OutsideCase):
	"""SLC-T1 left: a new mail (or any read action of a connected app) starts the routine, set
	from chat through the same sealed card and the same checks as the routine's screen. Fakes
	only for the app: the person's connection and the safe read are patched."""

	def setUp(self):
		super().setUp()
		from unittest.mock import patch

		from jarvis.agents import agent_apps, start_controls, trigger_apps

		self.checked = []
		for target, name, new in (
			(trigger_apps, "_check_app", lambda *a: self.checked.append(("app", a[2]["app"]))),
			(start_controls, "check_app_args", lambda *a: self.checked.append(("args", a[1]["action"]))),
			(agent_apps, "labels", lambda keys: {k: "Gmail" for k in keys}),
		):
			patcher = patch.object(target, name, new)
			patcher.start()
			self.addCleanup(patcher.stop)

	def test_the_card_says_when_it_starts_and_the_checks_ran(self):
		out = self.tool("propose_routine", **self.spec(trigger=dict(APP_START)))
		self.assertTrue(out["valid"], out)
		self.assertIn(("app", "gmail"), self.checked)
		self.assertIn(("args", "list_messages"), self.checked)
		self.assertIn("something new", out["note"])
		self.assertIn("switches it on", out["note"])
		self.assertIn("asks the person first", out["note"])

	def test_the_sealed_call_carries_the_app_start_and_the_routine_saves_off(self):
		card, sealed, _token = self.parked("save_routine", self.spec(trigger=dict(APP_START)))
		self.assertEqual(card["trigger"]["type"], "app_event")
		self.assertEqual(card["trigger"]["text"], "When something new arrives in Gmail")
		for key in ("app", "action", "args"):
			self.assertEqual(sealed["trigger"][key], APP_START[key])
		name = self.tool("save_routine", **sealed)["routine"]
		row = frappe.db.get_value(ROUTINE, name, ["trigger_type", "trigger_config", "enabled"], as_dict=True)
		self.assertEqual((row.trigger_type, row.enabled), ("app_event", 0))
		self.assertEqual(json.loads(row.trigger_config)["app"], "gmail")
		self.assertEqual(json.loads(row.trigger_config)["args"], {"q": "is:unread"})

	def test_an_app_the_person_has_not_connected_is_refused_before_a_card(self):
		from unittest.mock import patch

		from jarvis.agents import trigger_apps

		with patch.object(
			trigger_apps,
			"_check_app",
			side_effect=frappe.ValidationError("You have not connected gmail yet."),
		):
			out = self.tool("propose_routine", **self.spec(trigger=dict(APP_START)))
		self.assertFalse(out["valid"])
		self.assertIn("not connected", out["problems"][0])
		self.assertEqual(frappe.db.count(ROUTINE, {"agent": self.agent.name}), 0)

	def test_an_app_start_needs_an_app_and_an_action_and_keeps_text_short(self):
		for trigger in (
			{"type": "app_event"},
			{"type": "app_event", "app": "gmail"},
			{"type": "app_event", "app": "gmail", "action": "x" * 141},
			{"type": "app_event", "app": "gmail", "action": "a", "args": ["x"]},
		):
			with self.subTest(trigger=trigger):
				out = self.tool("propose_routine", **self.spec(trigger=trigger))
				self.assertFalse(out["valid"])
		self.assertEqual(
			self.tool("propose_routine", **self.spec(trigger={"type": "app_event"}))["problems"],
			[builder.APP_START_NEEDS],
		)

	def test_another_kinds_setting_on_an_app_start_is_refused(self):
		out = self.tool("propose_routine", **self.spec(trigger={**APP_START, "cron": "0 9 * * *"}))
		self.assertFalse(out["valid"])
		self.assertIn("cron", out["problems"][0])

	def test_a_stored_routine_is_never_changed_into_an_app_start(self):
		name = self.save(trigger={"type": "manual"})["routine"]
		message = self.refused(
			"save_routine",
			{
				"agent": self.agent.name,
				"routine": name,
				"steps": self.spec()["steps"],
				"trigger": dict(APP_START),
			},
		)
		self.assertEqual(message, builder.UPDATE_TO_APP)

	def test_the_guide_and_the_skill_name_the_app_start(self):
		self.assertIn("app_event", builder.GUIDE_TRIGGER)
		self.assertIn("app_event", app_step_guide.GUIDE["start"])
		self.assertIn("app_event", builder.GUIDE_FILE.read_text())
