"""Approve and Reject on WhatsApp: one draft, one tap, from the person who was asked."""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.chat.pending_actions._store import get_row
from jarvis.tests._pending_action_helpers import OTHER, OWNER, PA, as_user
from jarvis.tests.whatsapp._assistant_helpers import (
	CUSTOMER,
	INBOUND_DT,
	ITEM,
	MESSAGE_DT,
	NUMBER,
	AssistantCase,
	admin,
	draft_args,
)
from jarvis.whatsapp import inbound
from jarvis.whatsapp.assistant import answer, buttons, card, intake, reply, taps, turn_end

SENT = "wamid.CARD"
SUPPLIER = "WA Assistant Supplier"
ENTRY = "jarvis.chat.actions_api.enqueue_continuation"


def purchase_args() -> dict:
	"""A draft that takes the ordinary card of a chat, not the sales one."""
	return {
		"doctype": "Purchase Invoice",
		"values": {
			"company": frappe.db.get_value("Company", {}, "name"),
			"supplier": SUPPLIER,
			"items": [{"item_code": ITEM, "qty": 100, "rate": 200}],
		},
	}


class ButtonsCase(AssistantCase):
	def setUp(self):
		super().setUp()
		self.conv = self.assistant_chat()

	def ask(self, args=None) -> tuple[str, dict]:
		"""Propose a draft and send its message. ``(card, what admin was asked to send)``."""
		name = self.propose(self.conv, args)
		turn_end.on_turn_end(self.conv)
		with admin({"wamid": SENT}) as call:
			for queued in self.later.call_args_list:
				answer.deliver(*queued.args)
		self.later.reset_mock()
		return name, call.call_args.kwargs

	def tap(self, button_id, reply_to=SENT, sender=NUMBER, seconds=5) -> list[str]:
		"""A tap as admin hands it over. What the person then hears."""
		with patch.object(taps.queue, "enqueue_once"):
			row = inbound.record(
				{
					"wamid": f"wamid.{frappe.generate_hash(length=10)}",
					"from": sender,
					"type": "interactive",
					"text": "",
					"button_id": button_id,
					"reply_to": reply_to,
					"timestamp": 0,
				}
			)
		at = add_to_date(now_datetime(), seconds=seconds)
		frappe.db.set_value(INBOUND_DT, row, "received_at", at)
		frappe.db.commit()
		with admin() as call:
			taps.handle(sender)
		return [c.kwargs["text"] for c in call.call_args_list if c.args[0] == "send_text"]

	def status(self, name) -> str:
		return frappe.db.get_value(PA, name, "status")


class TestOffer(ButtonsCase):
	def test_the_message_shows_the_draft_itself_with_two_buttons(self):
		name, sent = self.ask()
		self.assertEqual([b["title"] for b in sent["buttons"]], ["Approve", "Reject"])
		for part in (CUSTOMER, "Quantity: 10", "1,200.00", "does not submit"):
			self.assertIn(part, sent["text"])
		self.assertLessEqual(len(sent["text"]), buttons.MAX_TEXT)
		self.assertEqual(buttons.read(sent["buttons"][0]["id"])[:2], ("approve", name))

	def test_only_one_new_draft_gets_buttons(self):
		name = self.propose(self.conv)
		row = get_row(name)
		draft = draft_args()
		calls = {
			"submit_doc": {"doctype": "Sales Invoice", "name": "X"},
			"cancel_doc": {"doctype": "Sales Invoice", "name": "X"},
			"delete_doc": {"doctype": "Sales Invoice", "name": "X"},
			"update_doc": draft,
			"send_whatsapp": draft,
		}
		for tool, args in calls.items():
			with self.subTest(tool), self._stored(row, args, tool=tool):
				self.assertIsNone(buttons.offer(name))
		for args in (
			{"docs": [draft, draft]},
			{**draft, "docs": [draft]},
			{**draft, "submit": 1},
			{"doctype": "Customer", "values": {"customer_name": "X"}},
			{"doctype": "User", "values": {"email": "x@example.com"}},
		):
			with self.subTest(args=args), self._stored(row, args):
				self.assertIsNone(buttons.offer(name))
		with self._stored(row, draft):
			self.assertTrue(buttons.offer(name))

	def test_a_draft_that_cannot_be_shown_in_full_gets_none(self):
		name = self.propose(self.conv)
		row = get_row(name)
		for args in (
			draft_args(remarks="x" * 1100),
			draft_args(remarks="Call 9876501234"),
			draft_args(items=[{"item_code": "A", "qty": 1, "no_such_field": 5}]),
		):
			with self.subTest(args=str(args)[-60:]), self._stored(row, args):
				self.assertIsNone(buttons.offer(name))
		with self._stored(row, draft_args(remarks="x\nTotal: 5")):
			self.assertIn("x Total: 5", buttons.offer(name)[0])  # a value cannot pass for a field

	def test_a_price_left_to_the_price_list_is_shown_or_there_are_no_buttons(self):
		args = draft_args()
		del args["values"]["items"][0]["rate"]
		name, sent = self.ask(args)
		part = self.shown(name)
		self.assertIn(f"x {part['items'][0]['rate']} = {part['items'][0]['amount']}", sent["text"])
		self.assertIn(f"Total: {part['total']}", sent["text"])
		row = frappe._dict({**get_row(name), "kind": "chat"})
		with self._stored(row, purchase_args()):
			self.assertTrue(buttons.offer(name))
		args = purchase_args()
		del args["values"]["items"][0]["rate"]
		with self._stored(row, args):
			self.assertIsNone(buttons.offer(name))

	def test_without_buttons_it_says_where_to_approve(self):
		with patch.object(buttons, "offer", return_value=None):
			_, sent = self.ask()
		self.assertNotIn("buttons", sent)
		self.assertIn("waiting for your approval in Jarvis", sent["text"])

	def _stored(self, row, args, **over):
		fake = frappe._dict({**row, **over})
		seal = patch.object(buttons._seal, "unseal_call", return_value={"args": args})
		stored = patch.object(buttons, "get_row", return_value=fake)
		return _both(seal, stored)


class TestTap(ButtonsCase):
	def test_approve_creates_one_draft_and_says_so_once(self):
		name, sent = self.ask()
		said = self.tap(sent["buttons"][0]["id"])
		self.assertEqual((self.status(name), self.drafts()), ("Executed", 1))
		self.assertEqual(len(said), 1)
		self.assertIn("not submitted", said[0])
		draft = frappe.db.get_value("Sales Invoice", {"owner": OWNER}, ["docstatus", "owner"], as_dict=True)
		self.assertEqual((draft.docstatus, draft.owner), (0, OWNER))
		self.assertEqual(frappe.db.get_value(PA, name, "decided_by"), OWNER)
		self.assertEqual(frappe.session.user, "Administrator")
		self.tap(sent["buttons"][0]["id"])
		self.tap(sent["buttons"][1]["id"])
		self.assertEqual((self.status(name), self.drafts()), ("Executed", 1))

	def test_reject_saves_nothing(self):
		name, sent = self.ask()
		self.assertEqual(self.tap(sent["buttons"][1]["id"]), [taps._REJECTED])
		self.assertEqual((self.status(name), self.drafts()), ("Discarded", 0))
		self.assertIn("already rejected", self.tap(sent["buttons"][0]["id"])[0])
		self.assertEqual(self.drafts(), 0)

	def test_the_ordinary_card_works_too_and_is_told_once(self):
		if not frappe.db.exists("Supplier", SUPPLIER):
			frappe.get_doc({"doctype": "Supplier", "supplier_name": SUPPLIER}).insert(
				ignore_permissions=True, ignore_mandatory=True
			)
			frappe.db.commit()
		mine = {"owner": OWNER, "supplier": SUPPLIER}
		self.addCleanup(frappe.db.commit)
		self.addCleanup(frappe.db.delete, "Purchase Invoice", mine)
		for button, status in ((0, "Executed"), (1, "Discarded")):
			with self.subTest(status):
				self.conv = self.assistant_chat()
				name, sent = self.ask(purchase_args())
				self.assertEqual(frappe.db.get_value(PA, name, "kind"), "chat")
				with patch(ENTRY, return_value={}):
					said = self.tap(sent["buttons"][button]["id"])
				self.assertEqual(self.status(name), status, said)
				self.assertEqual(len(said), 1)
		self.assertEqual(frappe.db.count("Purchase Invoice", {**mine, "docstatus": 0}), 1)

	def test_a_turn_that_reports_the_result_is_the_only_message(self):
		name, sent = self.ask()
		row = get_row(name)
		row.kind = "chat"
		since = now_datetime()
		self.assertFalse(taps._told_elsewhere(row, since))
		self.say(self.conv, "[System] Applied", origin="continuation")
		self.assertTrue(taps._told_elsewhere(row, since))
		with patch.object(taps, "_told_elsewhere", return_value=True):
			self.assertEqual(self.tap(sent["buttons"][1]["id"]), [])
		self.assertEqual(self.status(name), "Discarded")

	def test_a_tap_too_late_does_nothing(self):
		name, sent = self.ask()
		said = self.tap(sent["buttons"][0]["id"], seconds=buttons.VALID_MIN * 60 + 30)
		self.assertEqual((said, self.status(name), self.drafts()), ([taps._EXPIRED], "Pending", 0))

	def test_a_forged_or_misplaced_tap_does_nothing(self):
		name, sent = self.ask()
		good = sent["buttons"][0]["id"]
		for button_id, reply_to in (
			(good, "wamid.OTHER"),
			(good, ""),
			(good[:-16] + "0" * 16, SENT),
			("wa:submit:" + good.split(":", 2)[2], SENT),
			("wa:approve:nosuchcard:" + good[-16:], SENT),
			("approve", SENT),
		):
			with self.subTest(button_id=button_id, reply_to=reply_to):
				self.tap(button_id, reply_to)
				self.assertEqual((self.status(name), self.drafts()), ("Pending", 0))

	def test_the_buttons_count_only_on_the_message_that_carried_them(self):
		"""On a later answer of ours the 10 minutes would start again."""
		name, sent = self.ask()
		later = reply.queue_answer("later", conversation=self.conv, to=NUMBER, owner=OWNER)
		frappe.db.set_value(MESSAGE_DT, later, {"wamid": "wamid.LATER", "status": "Sent"})
		frappe.db.commit()
		said = self.tap(sent["buttons"][0]["id"], "wamid.LATER")
		self.assertEqual((said, self.status(name), self.drafts()), ([taps._NOT_OPEN], "Pending", 0))

	def test_a_number_that_changed_hands_cannot_decide(self):
		name, sent = self.ask()
		for over in ({"user": OTHER}, {"enabled": 0}):
			with self.subTest(over):
				tap = self._stored_tap(sent["buttons"][0]["id"])
				self.sender(**over)
				with admin() as call:
					taps.handle(NUMBER)
				self.assertFalse(call.called)
				self.assertEqual(frappe.db.get_value(INBOUND_DT, tap, "state"), "Ignored")
				self.assertEqual((self.status(name), self.drafts()), ("Pending", 0))
				self.sender()

	def test_a_card_changed_after_it_was_shown_does_not_run(self):
		"""Also when it changes between the first look and the lock."""
		name, sent = self.ask()
		frappe.db.set_value(PA, name, "summary", "Something else")
		frappe.db.commit()
		self.assertEqual(self.tap(sent["buttons"][0]["id"]), [taps._NOT_OPEN])
		with patch.object(taps, "_refusal", return_value=None):
			self.tap(sent["buttons"][0]["id"])
		self.assertEqual((self.status(name), self.drafts()), ("Pending", 0))

	def test_a_tap_is_never_a_message(self):
		_, sent = self.ask()
		self._stored_tap(sent["buttons"][0]["id"])
		self.assertEqual(intake._new_rows(NUMBER), [])
		self.assertEqual(intake._waiting_senders(), [])
		with patch.object(taps.queue, "enqueue_once") as queued:
			intake.queue_waiting()
		self.assertEqual(
			[c.args[1] for c in queued.call_args_list], ["jarvis.whatsapp.assistant.taps.handle"]
		)

	def _stored_tap(self, button_id) -> str:
		return self.store(button_id, message_type=taps.TYPE, reply_to=SENT)


class _both:
	def __init__(self, *patches):
		self.patches = patches

	def __enter__(self):
		for p in self.patches:
			p.start()

	def __exit__(self, *exc):
		for p in self.patches:
			p.stop()
