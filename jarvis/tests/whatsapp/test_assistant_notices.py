"""Nobody who wrote to the assistant is left without a word."""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis._redis_lock import release
from jarvis.chat import api as chat_api
from jarvis.tests.whatsapp._assistant_helpers import (
	INBOUND_DT,
	MESSAGE_DT,
	MSG,
	NUMBER,
	OTHER,
	OWNER,
	SETTINGS_DT,
	AssistantCase,
	admin,
)
from jarvis.whatsapp import recheck, sync
from jarvis.whatsapp.assistant import intake, notices

MISSED = "WhatsApp messages were missed"
SECRET_REASON = "Your trial has ended."


class NoticeCase(AssistantCase):
	def setUp(self):
		super().setUp()
		self.dispatch = self._patched("jarvis.chat.api._dispatch_turn")
		self.addCleanup(release, f"jarvis:whatsapp:missed:{OWNER}")
		release(f"jarvis:whatsapp:missed:{OWNER}")
		frappe.db.set_value(INBOUND_DT, {"whatsapp_user": NUMBER}, "state", "Ignored")

	def _patched(self, target, **kwargs):
		patcher = patch(target, return_value=None, **kwargs)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def _bells(self) -> list[str]:
		return frappe.get_all("Notification Log", filters={"for_user": OWNER}, pluck="subject")


class TestNotStarted(NoticeCase):
	def _give_up(self) -> str:
		name = self.store(minutes_ago=0.5)
		frappe.db.set_value(INBOUND_DT, name, "creation", add_to_date(now_datetime(), seconds=-30))
		frappe.db.commit()
		key = f"jarvis:whatsapp:assistant_attempts:{name}"
		self.addCleanup(frappe.cache().delete_value, key)
		frappe.cache().set_value(key, intake.MAX_ATTEMPTS - 1)
		with (
			patch.object(sync, "pull"),
			patch.object(chat_api, "validate_can_send", return_value=(False, SECRET_REASON)),
		):
			intake.handle_sender(NUMBER)
		self.assertEqual(frappe.db.get_value(INBOUND_DT, name, "state"), "Ignored")
		return name

	def _row(self, name: str):
		fields = ["name", "status", "to_number", "sent_by"]
		return frappe.db.get_value(MESSAGE_DT, {"idempotency_key": f"wa-notice-{name}"}, fields, as_dict=True)

	def test_only_the_asker_hears_it_and_never_the_reason(self):
		name = self._give_up()
		with admin() as call:
			notices.deliver(*self.notice.call_args.args)
		sent = call.call_args
		self.assertEqual(call.call_count, 1)
		self.assertIn(NUMBER, str(sent))
		self.assertIn("could not start", str(sent))
		self.assertNotIn(SECRET_REASON, str(sent))
		row = self._row(name)
		self.assertEqual((row.status, row.to_number, row.sent_by), ("Sent", NUMBER, OWNER))

	def test_nothing_goes_out_once_the_number_or_the_assistant_is_off(self):
		changes = {
			"assistant off": lambda: frappe.db.set_single_value(SETTINGS_DT, "assistant_enabled", 0),
			"relinked": lambda: self.sender(OTHER),
		}
		for case, change in changes.items():
			with self.subTest(case):
				self.sender()
				frappe.db.set_single_value(SETTINGS_DT, "assistant_enabled", 1)
				name = self._give_up()
				change()
				with admin() as call:
					notices.deliver(*self.notice.call_args.args)
				call.assert_not_called()
				self.assertEqual(self._row(name).status, "Failed")

	def test_the_recheck_leaves_a_notice_that_waits_for_its_job(self):
		message = self._row(self._give_up()).name
		at = add_to_date(now_datetime(), minutes=-5)
		frappe.db.set_value(MESSAGE_DT, message, {"creation": at, "modified": at}, update_modified=False)
		self.assertNotIn(message, recheck._queued(recheck.RECHECK_AFTER_MIN))

	def test_sending_it_again_needs_no_name(self):
		message = self._row(self._give_up()).name
		frappe.db.set_value(MESSAGE_DT, message, {"status": "Sent", "wamid": "wamid.NOTICE"})
		again = self.store("invoice ABC again")
		frappe.db.set_value(INBOUND_DT, again, "creation", add_to_date(now_datetime(), seconds=-30))
		frappe.db.commit()
		with patch.object(sync, "pull"):
			intake.handle_sender(NUMBER)
		conversation = frappe.db.get_value(INBOUND_DT, again, "conversation")
		self.assertTrue(frappe.db.exists(MSG, {"conversation": conversation, "role": "user"}))


class TestMissed(NoticeCase):
	def setUp(self):
		super().setUp()
		before = frappe.db.get_singles_dict(SETTINGS_DT)
		self.addCleanup(frappe.db.set_single_value, SETTINGS_DT, "cursor", before.cursor or 0)
		frappe.db.set_single_value(SETTINGS_DT, "cursor", 0)
		frappe.db.commit()

	def _pull(self, *pages) -> list:
		acked = []
		with (
			patch.object(sync.client, "pull_events", side_effect=list(pages)),
			patch.object(sync.client, "ack_events", side_effect=acked.append),
		):
			sync.pull()
		return acked

	def _page(self, seq: int, *numbers, more=False) -> dict:
		items = [{"seq": seq, "kind": "message_lost", "from": n} for n in numbers]
		return {"items": items, "next_seq": seq, "has_more": more}

	def test_one_bell_for_one_outage(self):
		acked = self._pull(self._page(1, NUMBER, NUMBER, more=True), self._page(2, NUMBER))
		self.assertEqual((acked, self._bells()), ([1, 2], [MISSED]))
		body = frappe.db.get_value("Notification Log", {"for_user": OWNER}, "email_content")
		self.assertIn("If you asked Priya", body)

	def test_a_page_that_is_not_saved_tells_nobody_until_it_is(self):
		with patch.object(sync, "_apply_status", side_effect=RuntimeError("database gone")):
			page = self._page(1, NUMBER)
			page["items"].append({"seq": 1, "kind": "status"})
			self._pull(page)
		self.assertEqual(self._bells(), [])
		self._pull(self._page(1, NUMBER))
		self.assertEqual(self._bells(), [MISSED])

	def test_only_people_the_assistant_would_have_heard(self):
		cases = {
			"stranger": lambda: frappe.db.delete("Jarvis WhatsApp User", {"name": NUMBER}),
			"unverified": lambda: self.sender(verified=0),
			"turned off": lambda: self.sender(enabled=0),
			"assistant off": lambda: frappe.db.set_single_value(SETTINGS_DT, "assistant_enabled", 0),
		}
		for seq, (case, change) in enumerate(cases.items(), start=1):
			with self.subTest(case):
				self.sender()
				change()
				frappe.db.commit()
				self.assertEqual((self._pull(self._page(seq, NUMBER)), self._bells()), ([seq], []))

	def test_a_bell_that_fails_does_not_stop_the_pull(self):
		with patch.object(notices, "claim", side_effect=RuntimeError("no redis")):
			self.assertEqual(self._pull(self._page(1, NUMBER)), [1])
