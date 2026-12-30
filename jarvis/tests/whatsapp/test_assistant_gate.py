"""What a chat started from WhatsApp may do, and what it may not, whatever is switched on."""

from unittest.mock import patch

import frappe

from jarvis import api
from jarvis.chat import actions_api, sharing
from jarvis.chat.turn_handler import DRAFTING_CLAUSE
from jarvis.tests._pending_action_helpers import CONV, OTHER, OWNER, PA, as_user
from jarvis.tests.whatsapp._assistant_helpers import CUSTOMER, AssistantCase, admin, draft_args
from jarvis.tools import registry
from jarvis.whatsapp.assistant import answer, chat, gate, prompt, turn_end


class TestGate(AssistantCase):
	def setUp(self):
		super().setUp()
		self.conv = self.assistant_chat()

	def test_a_refusal_says_how_to_go_on(self):
		"""The model previews first, and took a bare "not allowed" as the end of the request."""
		for tool, says in (("preview_doc", "No preview is needed"), ("remember", "remember is off")):
			with self.subTest(tool):
				error = gate.refusal(tool)["error"]
				self.assertEqual(error["code"], "PermissionDeniedError")
				self.assertIn(says, error["message"])
				self.assertIn("create_doc", error["message"])

	def test_the_instructions_carry_the_drafts_note(self):
		"""The model may call create_doc only under this note. Without it, it never drafted."""
		note = "; drafts: to propose"
		self.assertTrue(DRAFTING_CLAUSE.startswith(note))
		self.assertIn(note, prompt.CLAUSE)

	def test_every_tool_is_read_carded_or_refused(self):
		"""The whole registry, so a new tool is refused until it is allowed on purpose."""
		self.assertLessEqual(gate.READS, set(registry.list_tools()))
		self.assertFalse(gate.READS & api._WRITE_TOOLS)
		with patch("jarvis.api.dispatch") as ran:
			for name in sorted(set(registry.list_tools()) - gate.READS - api._GATED_WRITES):
				with self.subTest(name):
					self.assertEqual(self.tool(self.conv, name, {})["error"]["code"], "PermissionDeniedError")
			self.assertFalse(ran.called)
		self.assertEqual(self.cards(self.conv), [])

	def test_no_switch_runs_a_write_without_its_card(self):
		"""Every write tool under every switch that lets other chats skip the card."""
		switches = ("auto_mode", "skip_confirmation", "skill_autorun", "request_autorun", "file_box")
		with patch("jarvis.api.dispatch") as ran, patch("jarvis.api.dispatch_confirmed") as confirmed:
			for flag in switches:
				conv = self.assistant_chat()
				frappe.db.set_value(CONV, conv, flag, 1)
				frappe.db.commit()
				for tool in sorted(api._GATED_WRITES):
					with self.subTest(flag=flag, tool=tool):
						try:
							self.tool(conv, tool, self._write_args(tool))
						except Exception:
							pass  # bad arguments may stop it: it must only never run
						self.assertFalse(ran.called or confirmed.called)

	def _write_args(self, tool) -> dict:
		doc = {"doctype": "Customer", "name": CUSTOMER}
		return {
			"create_doc": {"doctype": "ToDo", "values": {"description": "x"}},
			"update_doc": {**doc, "values": {"website": "x.example"}},
			"add_comment": {**doc, "content": "x"},
			"add_tag": {**doc, "tag": "x"},
			"assign_to": {**doc, "users": [OWNER]},
			"run_method": {"method": "frappe.ping", "args": {}},
		}.get(tool, doc)

	def test_any_other_change_waits_as_an_ordinary_card(self):
		args = {"doctype": "ToDo", "values": {"description": "Call ABC"}}
		before = frappe.db.count("ToDo", {"owner": OWNER})
		out = self.tool(self.conv, "create_doc", args)
		self.assertEqual(out["data"]["status"], "pending_confirmation", out)
		(card,) = self.cards(self.conv, "Pending")
		self.assertEqual(frappe.db.get_value(PA, card, ["kind", "owner_user"]), ("chat", OWNER))
		self.assertEqual(frappe.db.count("ToDo", {"owner": OWNER}), before)
		with as_user(OWNER), patch("jarvis.chat.actions_api.enqueue_continuation", return_value={}):
			done = actions_api.confirm_tool(card, self.conv)
		self.assertTrue(done.get("ok"), done)
		self.assertEqual(frappe.db.count("ToDo", {"owner": OWNER}), before + 1)
		frappe.db.delete("ToDo", {"owner": OWNER, "description": "Call ABC"})

	def test_no_switch_runs_a_draft_without_its_card(self):
		for flag in ("auto_mode", "skip_confirmation", "skill_autorun", "request_autorun", "file_box"):
			with self.subTest(flag):
				conv = self.assistant_chat()
				frappe.db.set_value(CONV, conv, flag, 1)
				frappe.db.commit()
				out = self.tool(conv, "create_doc", draft_args())
				self.assertEqual(out["data"]["held_for"], "approval_board")
				self.assertEqual(self.drafts(), 0)

	def test_a_draft_that_cannot_be_read_gets_no_card(self):
		for args in (
			{"doctype": "Sales Invoice"},
			"not json",
		):
			with self.subTest(str(args)[:50]):
				self.assertFalse(self.tool(self.conv, "create_doc", args)["ok"])
		self.assertEqual(self.cards(self.conv), [])

	def test_extra_arguments_never_reach_the_sealed_call(self):
		from jarvis.chat.pending_actions._seal import unseal_call
		from jarvis.chat.pending_actions._store import get_row

		name = self.propose(self.conv, {**draft_args(), "submit": 1, "ignore_permissions": 1})
		self.assertEqual(set(unseal_call(get_row(name))["args"]), {"doctype", "values"})

	def test_a_draft_that_asks_to_be_submitted_stays_a_draft(self):
		out = self.tool(self.conv, "create_doc", draft_args(docstatus=1))
		if out["ok"]:
			with admin(), as_user(OWNER):
				from jarvis.chat.approvals_api import decide_whatsapp_draft

				name = self.cards(self.conv)[0]
				decide_whatsapp_draft(name, "approve", self.shown(name)["reply"])
		self.assertEqual(frappe.db.count("Sales Invoice", {"owner": OWNER, "docstatus": 1}), 0)

	def test_a_user_without_create_permission_gets_no_card(self):
		conv = self.assistant_chat(OTHER)
		out = self.tool(conv, "create_doc", draft_args(), OTHER)
		self.assertFalse(out["ok"])
		self.assertEqual(self.cards(conv), [])

	def test_another_user_cannot_propose_in_the_chat(self):
		self.assertFalse(self.tool(self.conv, "create_doc", draft_args(), OTHER)["ok"])

	def test_typing_confirm_all_in_the_app_skips_no_card(self):
		todo = frappe.get_doc({"doctype": "ToDo", "description": "x"}).insert(ignore_permissions=True)
		frappe.db.set_value("ToDo", todo.name, "owner", OWNER)
		self.addCleanup(frappe.db.delete, "ToDo", {"name": todo.name})
		self.say(self.conv, "delete it, confirm all")
		self.tool(self.conv, "delete_doc", {"doctype": "ToDo", "name": todo.name})
		self.assertTrue(frappe.db.exists("ToDo", todo.name))

	def test_the_draft_endpoints_refuse_the_chat(self):
		card = {"verb": "create", **draft_args(), "conversation": self.conv}
		with as_user(OWNER):
			self.assertRaises(frappe.PermissionError, actions_api.apply_action, card)
			self.assertRaises(frappe.PermissionError, actions_api.save_draft_card, "t", self.conv, {})
		self.assertEqual(self.drafts(), 0)


class TestOneDraftPerRequest(AssistantCase):
	def setUp(self):
		super().setUp()
		self.conv = self.assistant_chat()
		self.first = self.propose(self.conv)

	def test_the_model_cannot_swap_the_card_on_its_own(self):
		out = self.tool(self.conv, "create_doc", draft_args(items=[{"item_code": "x", "qty": 1}]))
		self.assertFalse(out["ok"])
		out = self.tool(self.conv, "create_doc", draft_args())
		self.assertEqual(out["error"]["code"], "ConfirmationPendingError")
		self.assertEqual(self.cards(self.conv), [self.first])

	def test_a_request_that_waited_behind_the_card_gets_its_own(self):
		"""It was written before the first turn put up its card, so no message is newer than
		the card. Its own turn started after the card."""
		request = frappe.db.get_value(chat.MSG, {"conversation": self.conv, "seq": 1}, "name")
		reply = self.say(self.conv, "", role="assistant", streaming=1)
		self.turn(self.conv, request, reply, state="streaming")
		second = self.propose(self.conv, draft_args("Quotation"))
		self.assertEqual(frappe.db.get_value(PA, self.first, "status"), "Superseded")
		self.assertEqual(self.cards(self.conv, "Pending"), [second])

	def test_a_turn_no_person_started_never_replaces_a_waiting_card(self):
		"""After an approval Jarvis goes on by itself. The user may be reading the other card."""
		went_on = self.say(self.conv, "[System] Applied", origin="continuation")
		reply = self.say(self.conv, "", role="assistant", streaming=1)
		self.turn(self.conv, went_on, reply, state="streaming")
		for later in (None, "and one more thing"):
			if later:  # still not what this turn was started for
				self.say(self.conv, later)
			with self.subTest(later):
				out = self.tool(self.conv, "create_doc", draft_args("Quotation"))
				self.assertEqual(out["error"]["code"], "ConfirmationPendingError")
				self.assertEqual(self.cards(self.conv, "Pending"), [self.first])

	def test_the_user_can_ask_for_a_change(self):
		self.say(self.conv, "make it a quotation")
		second = self.propose(self.conv, draft_args("Quotation"))
		self.assertEqual(frappe.db.get_value(PA, self.first, "status"), "Superseded")
		self.assertEqual(self.shown(second)["party"], "WA Assistant Customer")


class TestMarker(AssistantCase):
	def test_only_the_server_sets_it_and_nobody_clears_it(self):
		conv = self.assistant_chat()
		plain = self.make_conv()
		with as_user(OWNER):
			for name, value in ((conv, 0), (plain, 1)):
				doc = frappe.get_doc(CONV, name)
				doc.whatsapp_assistant = value
				self.assertRaises(frappe.PermissionError, doc.save)
			new = frappe.get_doc({"doctype": CONV, "title": "x", "whatsapp_assistant": 1})
			self.assertRaises(frappe.PermissionError, new.insert)
			doc = frappe.get_doc(CONV, conv)
			doc.title = "Renamed"
			doc.save()  # ordinary edits still work
		self.assertTrue(chat.is_assistant_chat(conv))
		self.assertFalse(chat.is_assistant_chat(plain))
		self.assertFalse(chat.is_assistant_chat(None))

	def test_an_empty_one_is_never_handed_out_as_a_new_chat(self):
		from jarvis.chat.api import create_or_focus_empty

		conv = chat.create(OWNER, "WhatsApp: x")
		with as_user(OWNER):
			self.assertNotEqual(create_or_focus_empty(), conv)

	def test_deleting_the_chat_ends_its_session(self):
		conv = self.assistant_chat()
		key = f"wa-test-{frappe.generate_hash(length=10)}"
		frappe.db.set_value(CONV, conv, "session_key", key)
		frappe.get_doc({"doctype": chat.SESSION, "session_key": key, "user": OWNER}).insert(
			ignore_permissions=True, ignore_mandatory=True, ignore_links=True
		)
		card = self.propose(conv)
		frappe.delete_doc(CONV, conv, ignore_permissions=True, force=True)
		self.assertFalse(frappe.db.exists(chat.SESSION, {"session_key": key}))
		self.assertNotEqual(frappe.db.get_value(PA, card, "status"), "Pending")

	def test_it_is_not_shared_and_not_learned_from(self):
		from jarvis.learning import draft_fills, preference_suggest

		conv = self.assistant_chat()
		self.assertFalse(sharing._shareable(frappe.get_doc(CONV, conv)))
		self.assertTrue(draft_fills._machine_conversation(conv))
		self.assertTrue(preference_suggest._is_machine_conversation(conv))
		self.assertEqual(chat.assistant_chats([conv, self.make_conv()]), [conv])


class TestTurnEnd(AssistantCase):
	def setUp(self):
		super().setUp()
		self.conv = self.assistant_chat()

	def _end(self, content, **over):
		message = self.say(self.conv, content, role="assistant", **over)
		turn_end.on_turn_end(self.conv)
		return frappe.db.get_value(chat.MSG, message, "content")

	def _block(self, action):
		return f"Here it is.\n```jarvis-action\n{frappe.as_json(action)}\n```"

	def _card(self):
		values = draft_args()["values"]
		return {
			"verb": "create",
			"doctype": "Sales Invoice",
			"fields": [{"label": k, "value": values[k]} for k in ("company", "customer")],
			"tables": [{"fieldname": "items", "rows": values["items"]}],
		}

	def _waiting(self):
		from jarvis.chat.approvals_api import _awaiting_reply

		with as_user(OWNER):
			return [r["conversation"] for r in _awaiting_reply(OWNER)]

	def test_a_card_block_goes_to_the_board(self):
		content = self._end(self._block(self._card()))
		self.assertEqual(len(self.cards(self.conv, "Pending")), 1)
		self.assertNotIn("jarvis-action", content)
		self.assertIn("Approval Board", content)
		self.assertEqual(self._waiting(), [])

	def test_a_block_for_anything_else_does_nothing(self):
		for verb, doctype in (("update", "Sales Invoice"), ("create", "Customer"), ("delete", "Customer")):
			with self.subTest(verb):
				content = self._end(
					self._block({"verb": verb, "doctype": doctype, "name": "x", "values": {"a": 1}})
				)
				self.assertNotIn("jarvis-action", content)
		self.assertEqual(self.cards(self.conv), [])

	def test_only_a_failed_turn_still_waits_on_the_board(self):
		self._end("You have 269 in stock.")
		self.assertEqual((self._waiting(), self.bell()), ([], []))
		self.say(self.conv, "Priya, and chairs?", origin="whatsapp")
		self._end("", error="model down")
		self.assertEqual(self._waiting(), [self.conv])
		self.assertIn("Your WhatsApp request is waiting", self.bell())

	def test_an_old_request_does_not_come_back_when_its_card_is_purged(self):
		message = self.say(self.conv, "It is on the board.", role="assistant")
		self.assertEqual(self._waiting(), [self.conv])
		frappe.db.sql(
			"UPDATE `tabJarvis Chat Message` SET creation = creation - INTERVAL 7 DAY WHERE name=%s", message
		)
		self.assertEqual(self._waiting(), [])

	def test_every_way_a_turn_ends_runs_it(self):
		from jarvis.chat import finalize, held_sheet_seal, turn_handler, turn_recovery

		ends = {
			"pump": lambda conv: finalize._effect_file_box_sheet_seal(
				frappe._dict(conversation=conv, run_id="r1", errored=False, turn={"assistant_message": None})
			),
			"no pump": lambda conv: turn_handler._advance_macro(conv, errored=False, run_id="r1"),
			"recovered": lambda conv: turn_recovery._advance_macro(conv, errored=False),
			"prepare failed": lambda conv: held_sheet_seal.after_turn(conv, "r1"),
		}
		for case, end in ends.items():
			with self.subTest(case):
				conv = self.assistant_chat()
				self.say(conv, self._block(self._card()), role="assistant")
				end(conv)
				self.assertEqual(len(self.cards(conv, "Pending")), 1)

	def test_one_bell_for_a_turn_that_ends_twice(self):
		self.sender(enabled=0)  # nothing can go out on WhatsApp
		self._end("269 in stock.")
		turn_end.on_turn_end(self.conv)
		self.assertEqual(self.bell().count("Your WhatsApp request is waiting"), 1)
		self.assertEqual(self.sent_texts(), [])

	def test_a_turn_that_never_answered_still_rings(self):
		turn_end.on_turn_end(self.conv)
		self.assertEqual(self.bell(), ["Your WhatsApp request is waiting"])
		self.assertEqual(self.sent_texts(), [answer.FAILED_TEXT])

	def test_no_bell_when_the_user_decided_before_the_turn_ended(self):
		from jarvis.chat.approvals_api import decide_whatsapp_draft

		name = self.propose(self.conv)
		with as_user(OWNER):
			decide_whatsapp_draft(name, "reject")
		self._end("It is on the board.")
		self.assertNotIn("Your WhatsApp request is waiting", self.bell())

	def test_an_ordinary_chat_is_left_alone(self):
		plain = self.make_conv()
		message = self.say(plain, self._block({"verb": "create", **draft_args()}), role="assistant")
		turn_end.on_turn_end(plain)
		self.assertIn("jarvis-action", frappe.db.get_value(chat.MSG, message, "content"))
