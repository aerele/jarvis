"""Approval Board notices (#3226): what the web app's bell reads and writes, and the
events that keep open tabs in step."""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.chat import approvals_api
from jarvis.notifications import api, channels, sync
from jarvis.tests._pending_action_helpers import OWNER, PA, SM_USER, as_user
from jarvis.tests.test_holiday_touch_api import _boot
from jarvis.tests.test_notifications import AR, LOG, NO_ACCESS, NoticeCase


class TestNoticeApi(NoticeCase):
	def setUp(self):
		super().setUp()
		self._clear_logs()
		self.addCleanup(self._clear_logs)

	def _clear_logs(self):
		frappe.db.rollback()
		frappe.db.delete(LOG, {"for_user": ["in", [OWNER, SM_USER, NO_ACCESS]]})
		frappe.db.commit()

	def bell(self, user, item, title="T"):
		channels.add_bell(user, AR, item, title, f"/jarvis/approvals/{item}")
		return channels.notice_name(AR, item, user)

	def names(self, user):
		with as_user(user):
			return {row["item_name"] for row in api.list_notices()["rows"]}

	def test_a_title_comes_back_as_plain_text(self):
		self.bell(OWNER, "a", 'Tom & "Co" <b>x</b>')
		with as_user(OWNER):
			out = api.list_notices()
		self.assertEqual(out["unread"], 1)
		row = out["rows"][0]
		self.assertEqual(row["title"], 'Tom & "Co" <b>x</b>')
		self.assertEqual((row["link"], row["read"]), ("/jarvis/approvals/a", False))

	def test_only_this_feature_and_only_ones_own(self):
		self.bell(OWNER, "mine")
		self.bell(SM_USER, "theirs")
		other = frappe.get_doc(
			{"doctype": LOG, "for_user": OWNER, "type": "Alert", "subject": "a share"}
		).insert(ignore_permissions=True)
		self.assertEqual(self.names(OWNER), {"mine"})
		self.assertEqual(self.names(SM_USER), {"theirs"})
		with as_user(OWNER):
			api.mark_notices_read()
		self.assertEqual(frappe.db.get_value(LOG, other.name, "read"), 0)

	def test_reading_never_touches_another_persons_notice(self):
		theirs = self.bell(SM_USER, "a")
		mine = self.bell(OWNER, "a")
		with as_user(OWNER):
			api.mark_notices_read(theirs)
			self.assertEqual(frappe.db.get_value(LOG, theirs, "read"), 0)
			api.mark_notices_read(mine)
		self.assertEqual(frappe.db.get_value(LOG, mine, "read"), 1)
		self.assertEqual(frappe.db.get_value(LOG, theirs, "read"), 0)

	def test_a_user_without_a_jarvis_role_is_refused(self):
		notice = self.bell(NO_ACCESS, "a")
		with as_user(NO_ACCESS):
			self.assertRaises(frappe.PermissionError, api.list_notices)
			self.assertRaises(frappe.PermissionError, api.mark_notices_read)
			self.assertRaises(frappe.PermissionError, api.mark_notices_read, notice)
		self.assertEqual(frappe.db.get_value(LOG, notice, "read"), 0)

	def test_a_name_that_is_not_a_notice_never_means_all(self):
		notice = self.bell(OWNER, "a")
		for bad in ("", "a-share", [], {}, 0, ["like", "%"]):
			with self.subTest(bad=bad), as_user(OWNER):
				self.assertRaises(frappe.ValidationError, api.mark_notices_read, bad)
		self.assertEqual(frappe.db.get_value(LOG, notice, "read"), 0)

	def test_the_page_is_told_whether_notices_are_on(self):
		for value, on in ((1, True), (0, False)):
			with patch.dict(frappe.conf, {"jarvis_approval_notices_enabled": value}), as_user(OWNER):
				self.assertIs(_boot(OWNER)["approval_notices_enabled"], on)

	def test_reading_tells_the_callers_other_tabs(self):
		first, second = self.bell(OWNER, "a"), self.bell(OWNER, "b")
		frappe.db.commit()
		self.published.reset_mock()
		with as_user(OWNER):
			api.mark_notices_read()
			frappe.db.commit()
			api.mark_notices_read()  # nothing left to read
			frappe.db.commit()
		self.published.assert_called_once()
		user, payload = self.published.call_args.args
		self.assertEqual((user, payload["kind"]), (OWNER, "notice:read"))
		self.assertEqual(set(payload["notices"]), {first, second})

	def test_a_failed_event_does_not_fail_the_read(self):
		notice = self.bell(OWNER, "a")
		frappe.db.commit()
		self.published.side_effect = RuntimeError("socket down")
		with as_user(OWNER):
			self.assertTrue(api.mark_notices_read(notice)["ok"])
			frappe.db.commit()
		self.assertEqual(frappe.db.get_value(LOG, notice, "read"), 1)

	def test_the_list_is_capped_but_the_count_is_not(self):
		for item in ("a", "b", "c"):
			self.bell(OWNER, item)
		with patch.object(api, "LIMIT", 2), as_user(OWNER):
			out = api.list_notices()
		self.assertEqual((len(out["rows"]), out["unread"]), (2, 3))

	def test_switched_off_lists_nothing(self):
		self.bell(OWNER, "a")
		with patch.dict(frappe.conf, {"jarvis_approval_notices_enabled": 0}), as_user(OWNER):
			self.assertEqual(api.list_notices(), {"rows": [], "unread": 0})

	def test_events_name_the_notice_and_say_if_it_was_unread(self):
		name = self.park(self.make_conv(), kind="file_box_held")
		sync.sync(PA, name)
		self.assertEqual(self.events("notice:new")[OWNER]["item_name"], name)
		with as_user(SM_USER):
			api.mark_notices_read(channels.notice_name(PA, name, SM_USER))
		self.set_col(name, status="Discarded")
		sync.sync(PA, name)
		closed = self.events("notice:closed")
		self.assertEqual(closed[OWNER]["notice"], channels.notice_name(PA, name, OWNER))
		self.assertEqual((closed[OWNER]["was_unread"], closed[SM_USER]["was_unread"]), (True, False))

	def test_an_agent_made_file_box_question_pops_for_its_owner(self):
		conv = self.make_conv()
		frappe.db.set_value("Jarvis Conversation", conv, "file_box", 1)
		sync.sync(AR, self.request(conversation=conv))
		self.assertTrue(self.events("notice:new")[OWNER]["toast"])

	def test_one_wiki_note_can_be_asked_for_by_name(self):
		from jarvis import api as dispatch
		from jarvis.tests.test_wiki_write_review import _ARGS

		conv = self.make_conv()
		names = [
			dispatch._propose_file_box_wiki_write({**_ARGS, "slug": f"party-{n}-co"}, conv)["approval"]
			for n in ("one", "two")
		]
		self.requests.extend(names)
		with as_user(SM_USER):
			out = approvals_api.list_wiki_write_proposals(name=names[0])
		self.assertEqual([row["name"] for row in out["rows"]], [names[0]])
