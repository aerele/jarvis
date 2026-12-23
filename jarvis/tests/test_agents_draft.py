"""BLD-1: the draft agent. A new agent from the builder is its owner's draft: only the owner
chats with it (web), no routine or channel runs it, nobody else sees it, until it goes live.

One test per door: sharing, the agents list and read for other people, the permission query,
the run door (chat, routine, channel, try), switching a routine on, Telegram, the old schedule,
the builder's save and Go live, and the guided test (BLD-5)."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis import api
from jarvis.agents import access, api_agents, builder, door, guided_test, routine_store
from jarvis.jarvis.doctype.jarvis_user_agent.jarvis_user_agent import get_permission_query_conditions
from jarvis.tests._user_agent_helpers import DOCTYPE, ONE_STEP, OTHER, OWNER, UserAgentCase, _as

ROUTINE = "Jarvis Routine"


class DraftCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.chat.user_agent_scheduler.entitlement_code", return_value=None))
		# No model pool read over the network: nothing offered, the workspace default is used.
		self._start(patch("jarvis.chat.api.chat_picker_models", return_value=[]))
		frappe.db.delete(ROUTINE)
		self.addCleanup(frappe.set_user, "Administrator")
		self.draft = self.make_agent(agent_name="Draft bot", enabled=1, is_draft=1)
		self.forget_budget(self.draft.name)

	def forget_budget(self, agent_name):
		"""Redis does not roll back with the test: start and end from zero."""
		keys = [door.budget_key(agent_name, user) for user in (OWNER, OTHER)]
		self.addCleanup(lambda: frappe.cache.delete(*keys))
		frappe.cache.delete(*keys)

	def force_shared(self, name):
		"""A draft row shared with OTHER behind the controller's back (an old row, a raw write):
		the use doors must still keep OTHER out."""
		frappe.db.set_value(DOCTYPE, name, "visibility", "Shared")
		child = frappe.new_doc("Jarvis User Agent Access")
		child.update(
			{
				"name": frappe.generate_hash(length=10),
				"idx": 1,
				"parent": name,
				"parenttype": DOCTYPE,
				"parentfield": "access",
				"principal_type": "User",
				"principal": OTHER,
			}
		)
		child.db_insert()

	def pass_try(self, name):
		"""M-159: Go live needs 3 test answers marked right; these tests are about the draft doors."""
		tests = [{"question": f"Q{n}", "expect": f"A{n}", "verdict": "right"} for n in range(3)]
		frappe.db.set_value(DOCTYPE, name, "test_questions", json.dumps(tests))

	def save_as(self, user, name, **values):
		with _as(user):
			doc = frappe.get_doc(DOCTYPE, name)
			doc.update(values)
			doc.save()
		return doc


class TestDraftAccess(DraftCase):
	def test_the_owner_may_use_a_draft(self):
		self.assertTrue(access.may_use(self.draft.name, OWNER))
		door.check(self.draft.name, OWNER, kind="chat")

	def test_a_shared_person_never_reaches_a_draft(self):
		self.force_shared(self.draft.name)
		self.assertFalse(access.may_use(self.draft.name, OTHER))
		# A caller that read the row without is_draft: the draft is read again, never assumed live.
		row = frappe._dict(name=self.draft.name, owner=OWNER, enabled=1, visibility="Shared")
		self.assertFalse(access.reaches(row, OTHER))
		self.assertFalse(access.row_allows(row, OTHER))
		with self.assertRaises(frappe.PermissionError):
			door.check(self.draft.name, OTHER, kind="chat")
		# Live, the same share lets OTHER in.
		frappe.db.set_value(DOCTYPE, self.draft.name, "is_draft", 0)
		self.assertTrue(access.may_use(self.draft.name, OTHER))

	def test_other_people_do_not_see_a_draft_in_the_list_or_by_name(self):
		self.force_shared(self.draft.name)
		with _as(OTHER):
			listed = [a["name"] for a in api_agents.list_agents()["data"]]
			self.assertNotIn(self.draft.name, listed)
			with self.assertRaises(frappe.PermissionError):
				api_agents.get_agent(self.draft.name)
		with _as(OWNER):
			mine = {a["name"]: a for a in api_agents.list_agents()["data"]}
		self.assertTrue(mine[self.draft.name]["draft"])

	def test_the_permission_query_hides_a_draft_from_other_people(self):
		self.assertIn("is_draft", get_permission_query_conditions(OTHER))
		self.force_shared(self.draft.name)
		with _as(OTHER):
			names = frappe.get_list(DOCTYPE, pluck="name")
		self.assertNotIn(self.draft.name, names)


class TestDraftDoors(DraftCase):
	def test_the_run_door_lets_only_the_owners_chat_and_try_through(self):
		door.check(self.draft.name, OWNER, kind="chat")
		door.check(self.draft.name, OWNER, kind="try")
		for kind in ("routine", "channel"):
			with self.subTest(kind=kind), self.assertRaisesRegex(frappe.PermissionError, "draft"):
				door.check(self.draft.name, OWNER, kind=kind)
		frappe.db.set_value(DOCTYPE, self.draft.name, "is_draft", 0)
		door.check(self.draft.name, OWNER, kind="routine")

	def test_a_channel_message_to_a_draft_gets_the_plain_sentence(self):
		from jarvis.agents import channels

		sentence = channels._admit(self.draft.name, OWNER)
		self.assertIn("draft", sentence)

	def test_a_routine_on_a_draft_is_kept_off(self):
		values = {"agent": self.draft.name, "title": "Monday list", "steps": [dict(ONE_STEP)]}
		name = routine_store.save_routine(values, owner=OWNER)
		with _as(OWNER), self.assertRaisesRegex(frappe.ValidationError, "draft"):
			routine_store.set_enabled(name, True, owner=OWNER)
		self.assertEqual(frappe.db.get_value(ROUTINE, name, "enabled"), 0)
		frappe.db.set_value(DOCTYPE, self.draft.name, "is_draft", 0)
		with _as(OWNER):
			try:
				routine_store.set_enabled(name, True, owner=OWNER)
			except frappe.ValidationError as e:  # another rule may refuse it
				self.assertNotIn("draft", str(e))

	def test_a_draft_is_never_shared_on_telegram_or_on_a_schedule(self):
		with self.assertRaisesRegex(frappe.ValidationError, "share it"):
			with _as(OWNER):
				api_agents.set_access(self.draft.name, "Shared", [{"type": "User", "principal": OTHER}])
		with self.assertRaisesRegex(frappe.ValidationError, "Telegram"):
			self.save_as(OWNER, self.draft.name, telegram_enabled=1)
		with self.assertRaisesRegex(frappe.ValidationError, "schedule"):
			self.save_as(OWNER, self.draft.name, schedule_enabled=1, schedule_prompt="Report.")

	def test_go_live_is_the_owners_and_a_live_agent_stays_live(self):
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_agents.go_live(self.draft.name)
		self.pass_try(self.draft.name)
		with _as(OWNER):
			out = api_agents.go_live(self.draft.name)["data"]
		self.assertFalse(out["draft"])
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.draft.name, "is_draft"), 0)
		with _as(OWNER):
			api_agents.set_access(self.draft.name, "Shared", [{"type": "User", "principal": OTHER}])
		self.assertTrue(access.may_use(self.draft.name, OTHER))
		with self.assertRaisesRegex(frappe.ValidationError, "draft again"):
			self.save_as(OWNER, self.draft.name, is_draft=1)

	def test_an_agent_made_on_the_agents_page_is_live(self):
		with _as(OWNER):
			out = api_agents.create_agent("Page bot")["data"]
		self.assertFalse(out["draft"])


class TestBuilderDraft(DraftCase):
	def test_the_builder_saves_a_new_agent_as_a_draft(self):
		with _as(OWNER):
			r = api.dispatch_confirmed(
				"save_agent", {"agent_name": "Built bot", "tools": ["get_list"]}, allow_risky=True
			)
		self.assertTrue(r["ok"], r)
		self.assertTrue(r["data"]["draft"])
		self.assertIn("draft", r["data"]["note"])
		row = frappe.db.get_value(DOCTYPE, r["data"]["name"], ["is_draft", "enabled"], as_dict=True)
		self.assertEqual((row.is_draft, row.enabled), (1, 1))

	def test_a_new_agent_cannot_skip_the_draft(self):
		with _as(OWNER), self.assertRaisesRegex(frappe.ValidationError, "starts as a draft"):
			builder.precheck("save_agent", {"agent_name": "Eager", "live": True})

	def test_the_card_and_the_sealed_call_take_a_draft_live(self):
		with _as(OWNER):
			sealed = builder.precheck("save_agent", {"agent": self.draft.name, "live": True})
			self.assertEqual(sealed, {"agent": self.draft.name, "live": True})
			self.assertEqual(builder.precheck("save_agent", sealed), sealed, "the sealed form is final")
			card = builder.confirm_card("save_agent", sealed)
			line = builder.describe_save("save_agent", sealed)
		self.assertFalse(card["is_draft"])
		self.assertNotIn("draft", card, "the key draft means a draft card to every chat surface")
		self.assertTrue(card["goes_live"])
		self.assertIn("goes live", line)
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.draft.name, "is_draft"), 1, "nothing saved yet")
		self.pass_try(self.draft.name)
		with _as(OWNER):
			r = api.dispatch_confirmed("save_agent", sealed, allow_risky=True)
		self.assertTrue(r["ok"], r)
		self.assertFalse(r["data"]["draft"])
		self.assertEqual(frappe.db.get_value(DOCTYPE, self.draft.name, "is_draft"), 0)

	def test_a_new_agents_card_says_draft(self):
		with _as(OWNER):
			sealed = builder.precheck("save_agent", {"agent_name": "Carded", "tools": ["get_list"]})
			card = builder.confirm_card("save_agent", sealed)
			line = builder.describe_save("save_agent", sealed)
		self.assertNotIn("live", sealed)
		self.assertTrue(card["is_draft"])
		self.assertNotIn("draft", card, "the key draft means a draft card to every chat surface")
		self.assertFalse(card["goes_live"])
		self.assertIn("as a draft", line)


TESTS = [
	{"question": "Who owes us most?", "expect": "Asha Traders, 42,000"},
	{"question": "Remind Asha Traders?", "expect": "No: Asha has an open dispute"},
	{"question": "How many invoices are overdue?", "expect": "42"},
]


class TestGuidedTest(DraftCase):
	"""BLD-5 (M-129 BQ1 A): the builder writes test questions, the owner marks the answers."""

	def test_a_question_that_stays_keeps_its_mark(self):
		kept = json.dumps([{**TESTS[0], "verdict": "right"}, {**TESTS[1], "verdict": "wrong"}])
		changed = {"question": TESTS[1]["question"], "expect": "No reminder"}
		out = guided_test.clean([TESTS[0], changed, TESTS[0]], kept)
		self.assertEqual([t["verdict"] for t in out], ["right", ""], "a repeat is dropped, a change unmarked")
		with self.assertRaisesRegex(frappe.ValidationError, "at most 5"):
			guided_test.clean(TESTS * 2)
		with self.assertRaisesRegex(frappe.ValidationError, "expect"):
			guided_test.clean([{"question": "Only a question"}])

	def test_the_builder_saves_the_tests_and_the_card_shows_them(self):
		with _as(OWNER):
			sealed = builder.precheck("save_agent", {"agent_name": "Tested", "tests": TESTS})
			self.assertEqual(sealed["tests"], TESTS)
			self.assertEqual(builder.precheck("save_agent", sealed), sealed, "the sealed form is final")
			card = builder.confirm_card("save_agent", sealed)
			r = api.dispatch_confirmed("save_agent", sealed, allow_risky=True)
		self.assertEqual(card["tests"], {"changed": True, "count": 3, "items": TESTS})
		self.assertTrue(r["ok"], r)
		stored = guided_test.stored(frappe.db.get_value(DOCTYPE, r["data"]["name"], "test_questions"))
		self.assertEqual([t["verdict"] for t in stored], ["", "", ""])
		# A new agent without tests carries none in its call.
		with _as(OWNER):
			plain = builder.precheck("save_agent", {"agent_name": "Untested"})
		self.assertNotIn("tests", plain)

	def test_the_owner_marks_answers_and_the_builder_reads_them(self):
		with _as(OWNER):
			api_agents.update_agent(self.draft.name, tests=TESTS)
			out = api_agents.mark_test(self.draft.name, 1, "wrong")["data"]
		self.assertEqual([t["verdict"] for t in out["tests"]], ["", "wrong", ""])
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_agents.mark_test(self.draft.name, 0, "right")
		with _as(OWNER):
			with self.assertRaisesRegex(frappe.ValidationError, "not found"):
				api_agents.mark_test(self.draft.name, 7, "right")
			with self.assertRaisesRegex(frappe.ValidationError, "right or wrong"):
				api_agents.mark_test(self.draft.name, 0, "maybe")
			read = builder.propose_agent(agent=self.draft.name)
		self.assertEqual(read["tests"][1], {**TESTS[1], "verdict": "wrong"})

	def test_a_question_typed_in_the_chat_is_marked_whatever_the_number_of_tests(self):
		five = [*TESTS, {"question": "Fourth?", "expect": "a"}, {"question": "Fifth?", "expect": "b"}]
		long_one = "Tell me   about " + "x" * 400
		with _as(OWNER):
			api_agents.update_agent(self.draft.name, tests=five)
			same = api_agents.mark_chat_answer(self.draft.name, TESTS[0]["question"], "right")["data"]
			self.assertEqual(
				[t["verdict"] for t in same["tests"]], ["right", "", "", "", ""], "a known question is marked"
			)
			# the builder's five tests do not take the room of a typed question
			new = api_agents.mark_chat_answer(self.draft.name, "Who pays  the rent?", "wrong")["data"]
			self.assertEqual(
				new["tests"][5],
				{"question": "Who pays the rent?", "expect": guided_test.CHAT_EXPECT, "verdict": "wrong"},
			)
			# a long prompt is kept by its first 300 characters, and the same prompt finds its row again
			api_agents.mark_chat_answer(self.draft.name, long_one, "wrong")
			again = api_agents.mark_chat_answer(self.draft.name, long_one, "right")["data"]
			self.assertEqual(len(again["tests"]), 7)
			self.assertEqual(len(again["tests"][6]["question"]), guided_test.MAX_TEXT)
			self.assertEqual(again["tests"][6]["verdict"], "right")
			# the builder saves its tests again: the typed ones stay, with their marks
			kept = api_agents.update_agent(self.draft.name, tests=guided_test.call_form(json.dumps(five)))
			self.assertEqual(
				[t["verdict"] for t in kept["data"]["tests"]], ["right", "", "", "", "", "wrong", "right"]
			)
			with self.assertRaisesRegex(frappe.ValidationError, "right or wrong"):
				api_agents.mark_chat_answer(self.draft.name, TESTS[0]["question"], "")
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_agents.mark_chat_answer(self.draft.name, "Mine now?", "right")

	def test_the_oldest_typed_question_makes_room_and_a_wrong_one_stays(self):
		typed = [
			{
				"question": f"T{n}?",
				"expect": guided_test.CHAT_EXPECT,
				"verdict": "wrong" if n == 0 else "right",
			}
			for n in range(guided_test.MAX_CHAT)
		]
		out = json.loads(guided_test.mark_question(json.dumps([*TESTS, *typed]), "One more?", "right"))
		questions = [t["question"] for t in out]
		self.assertEqual(len(out), len(TESTS) + guided_test.MAX_CHAT)
		self.assertIn("T0?", questions, "a wrong mark still blocks Go live: it is not dropped first")
		self.assertNotIn("T1?", questions)
		self.assertEqual(
			questions[:3], [t["question"] for t in TESTS], "the builder's tests are never dropped"
		)

	def test_a_wrong_answer_is_corrected_into_a_rule_of_this_agent(self):
		before = frappe.db.get_value(DOCTYPE, self.draft.name, "instructions")
		with _as(OWNER):
			api_agents.update_agent(self.draft.name, tests=TESTS)
			api_agents.mark_chat_answer(self.draft.name, TESTS[1]["question"], "wrong")
			api_agents.mark_chat_answer(self.draft.name, 'Who is "top"?', "wrong")
			out = api_agents.correct_chat_answer(
				self.draft.name, TESTS[1]["question"], "  Never remind  a disputed customer. "
			)
			self.assertEqual(
				[t["verdict"] for t in out["data"]["tests"]],
				["", "", "", "wrong"],
				"only the corrected question loses its mark",
			)
			api_agents.correct_chat_answer(self.draft.name, 'Who is "top"?', "Rank by amount owed.")
			with self.assertRaisesRegex(frappe.ValidationError, "what it should do instead"):
				api_agents.correct_chat_answer(self.draft.name, TESTS[0]["question"], "   ")
		row = frappe.db.get_value(DOCTYPE, self.draft.name, ["instructions", "sync_status"], as_dict=True)
		self.assertEqual(
			row.instructions,
			before.rstrip()
			+ "\n\n## Corrections"
			+ '\n- Asked "Remind Asha Traders?": Never remind a disputed customer.'
			+ "\n- Asked \"Who is 'top'?\": Rank by amount owed.",
		)
		self.assertEqual(row.sync_status, "Pending", "the agent must pick the new rule up")
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_agents.correct_chat_answer(self.draft.name, TESTS[0]["question"], "Mine now.")

	def test_a_correction_goes_inside_its_section_and_a_live_agent_refuses_it(self):
		text = 'Do the job.\n\n## Corrections\n- Asked "A?": One.\n\n## Voice\nShort.'
		self.assertEqual(
			guided_test.with_correction(text, "B?", "Two."),
			'Do the job.\n\n## Corrections\n- Asked "A?": One.\n- Asked "B?": Two.\n\n## Voice\nShort.',
		)
		self.assertEqual(
			guided_test.with_correction(text, "A?", "One, changed."),
			'Do the job.\n\n## Corrections\n- Asked "A?": One, changed.\n\n## Voice\nShort.',
			"a second correction of the same question replaces the first",
		)
		self.pass_try(self.draft.name)
		with _as(OWNER):
			api_agents.go_live(self.draft.name)
			with self.assertRaisesRegex(frappe.ValidationError, "is live"):
				api_agents.correct_chat_answer(self.draft.name, "Q0", "Too late.")

	def test_other_people_never_get_the_tests(self):
		with _as(OWNER):
			api_agents.update_agent(self.draft.name, tests=TESTS)
		self.pass_try(self.draft.name)
		with _as(OWNER):
			api_agents.go_live(self.draft.name)
			api_agents.set_access(self.draft.name, "Shared", [{"type": "User", "principal": OTHER}])
		with _as(OTHER):
			dto = api_agents.get_agent(self.draft.name)["data"]
		self.assertEqual(dto["tests"], [])
