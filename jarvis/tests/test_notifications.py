"""Approval Board notices (#3226): for each kind of item, the people who can answer
it get one notice and nobody else does; it goes when the item is answered."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import approval_reviewers, user_settings_api
from jarvis.notifications import channels, sources, sweep, sync, trigger
from jarvis.tests._pending_action_helpers import (
	CONV,
	OTHER,
	OWNER,
	PA,
	SM_USER,
	PendingActionTestMixin,
	as_user,
	ensure_user,
)

AR = "Jarvis Approval Request"
LOG = "Notification Log"
SETTINGS = "Jarvis User Settings"
OFF = "notice-disabled-sm@example.com"
NO_ACCESS = "notice-no-access@example.com"
PEOPLE = {OWNER, OTHER, SM_USER, OFF, NO_ACCESS}
PUBLISH = "jarvis.chat.events.publish_to_user"


class NoticeCase(PendingActionTestMixin, FrappeTestCase):
	def setUp(self):
		super().setUp()
		ensure_user(OFF, ("Jarvis User", "System Manager"))
		frappe.db.set_value("User", OFF, "enabled", 0)
		ensure_user(NO_ACCESS, ())
		frappe.db.delete("Has Role", {"parent": NO_ACCESS, "parenttype": "User"})
		frappe.clear_cache(user=NO_ACCESS)
		self.requests = []
		# A test frappe runs queued jobs at once; hold the board's own, for a test to run.
		self.jobs, self.job_ids = [], []
		enqueue = patch.object(frappe, "enqueue", side_effect=self._enqueue)
		enqueue.start()
		self.addCleanup(enqueue.stop)
		conf = patch.dict(frappe.conf)
		conf.start()
		self.addCleanup(conf.stop)
		frappe.conf.pop("jarvis_approval_notices_enabled", None)  # on by default, as on a real site
		publish = patch(PUBLISH)
		self.published = publish.start()
		self.addCleanup(publish.stop)
		frappe.cache.delete_keys("jarvis_notice_error")
		self._wipe()
		self.addCleanup(self._wipe)
		frappe.db.commit()

	def _enqueue(self, method, **kwargs):
		if str(method).startswith("jarvis.notifications."):
			kwargs.pop("queue")
			kwargs.pop("enqueue_after_commit")
			self.job_ids.append(kwargs.pop("job_id"))
			self.assertTrue(kwargs.pop("deduplicate"))
			self.jobs.append((method, kwargs))

	def _wipe(self):
		frappe.db.rollback()
		frappe.db.delete(LOG, {"name": ["like", channels.PREFIX + "%"]})
		for name in self.requests:
			frappe.db.delete(AR, {"name": name})
			frappe.db.delete("DocShare", {"share_doctype": AR, "share_name": name})
			frappe.db.delete(approval_reviewers.GRANT, {"approval": name})
		frappe.db.delete(SETTINGS, {"user": ["in", list(PEOPLE)]})
		frappe.db.delete("Notification Settings", {"name": ["in", list(PEOPLE)]})
		frappe.db.commit()

	def request(self, *, conversation=None, owner=OWNER, **columns):
		"""A board row, then the server-owned columns written past the controller."""
		with as_user(owner):
			doc = frappe.get_doc(
				{
					"doctype": AR,
					"title": columns.pop("title", "Pick a warehouse"),
					"question": "Which one?",
					"status": "Pending",
					"source": "File Box",
					"conversation": conversation,
				}
			).insert(ignore_permissions=True)
		if columns:
			frappe.db.set_value(AR, doc.name, columns, update_modified=False)
		frappe.db.set_value(AR, doc.name, "owner", owner, update_modified=False)
		self.requests.append(doc.name)
		frappe.db.commit()
		return doc.name

	def sync(self, name, doctype=AR):
		sync.sync(doctype, name)
		return channels.notified_users(doctype, name) & PEOPLE

	def notice(self, name, user, doctype=AR):
		return frappe.db.get_value(
			LOG,
			channels.notice_name(doctype, name, user),
			["subject", "link", "read", "type", "document_name"],
			as_dict=True,
		)

	def events(self, kind):
		return {c.args[0]: c.args[1] for c in self.published.call_args_list if c.args[1]["kind"] == kind}


class TestPendingActionNotices(NoticeCase):
	def test_chat_card_reaches_only_its_owner_and_only_after_the_badge_delay(self):
		conv = self.make_conv()
		name = self.park(conv)
		self.assertEqual(self.sync(name, PA), set())
		self.set_col(name, creation=frappe.utils.add_to_date(None, minutes=-11))
		self.assertEqual(self.sync(name, PA), {OWNER})
		self.assertEqual(self.notice(name, OWNER, PA).link, f"/jarvis/c/{conv}")
		self.assertFalse(self.events("notice:new")[OWNER]["toast"])

	def test_a_chat_card_is_named_in_plain_words(self):
		for tool, card, title in (
			(
				"create_doc",
				{"kind": "create", "doctype": "Supplier", "name": "Acme"},
				"New supplier: Acme",
			),
			("create_doc", {"kind": "create", "doctype": "ToDo", "name": None}, "New todo"),
			(
				"update_doc",
				{"kind": "update", "doctype": "Sales Order", "name": "SO-1"},
				"Update sales order: SO-1",
			),
			(
				"submit_doc",
				{"kind": "verb", "verb": "Submit", "doctype": "Sales Order", "targets": ["SO-1"], "count": 1},
				"Submit sales order: SO-1",
			),
			(
				"cancel_doc",
				{
					"kind": "verb",
					"verb": "Cancel",
					"doctype": "Sales Order",
					"targets": ["A", "B"],
					"count": 3,
				},
				"Cancel sales order: A + 2 more",
			),
			(
				"apply_workflow_action",
				{"kind": "verb", "verb": "apply", "action": "Approve", "doctype": "Leave Application"},
				"Approve leave application",
			),
			("send_email", {"kind": "email"}, "Send email"),
			("jarvis__send_email", None, "Send email"),
		):
			doc = frappe._dict(tool=tool, card=json.dumps(card), summary=f"{tool} doctype=X")
			with self.subTest(tool=tool, card=card):
				self.assertEqual(sources.ChatCard().title(doc), title)
				self.assertEqual(sources.SharedChatCard().title(doc), title)

	def test_held_record_reaches_its_owner_and_managers(self):
		name = self.park(self.make_conv(), kind="file_box_held")
		self.assertEqual(self.sync(name, PA), {OWNER, SM_USER})
		self.assertEqual(self.notice(name, SM_USER, PA).link, f"/jarvis/approvals?held={name}")
		toasts = {user: event["toast"] for user, event in self.events("notice:new").items()}
		self.assertEqual((toasts[OWNER], toasts[SM_USER]), (False, True))

	def test_sheet_waits_until_sealed_stays_while_applying_and_closes_when_done(self):
		name = self.park(self.make_conv(), kind="file_box_held")
		self.set_col(name, kind="file_box_sheet", collecting=1)
		self.assertEqual(self.sync(name, PA), set())
		self.set_col(name, collecting=0)
		self.assertEqual(self.sync(name, PA), {OWNER, SM_USER})
		self.set_col(name, status="Executing")
		self.assertEqual(self.sync(name, PA), {OWNER, SM_USER})
		self.set_col(name, status="Executed")
		self.assertEqual(self.sync(name, PA), set())
		self.assertIn(SM_USER, self.events("notice:closed"))

	def test_a_deleted_item_takes_its_notices_with_it(self):
		name = self.park(self.make_conv(), kind="file_box_held")
		self.sync(name, PA)
		frappe.db.sql(f"DELETE FROM `tab{PA}` WHERE name=%s", name)
		frappe.db.commit()
		self.assertEqual(self.sync(name, PA), set())


class TestRequestNotices(NoticeCase):
	def test_board_question_reaches_the_chat_owner_and_managers_only(self):
		conv = self.make_conv()
		name = self.request(conversation=conv)
		frappe.share.add_docshare(AR, name, OTHER, read=1, flags={"ignore_share_permission": True})
		frappe.db.commit()
		self.assertEqual(self.sync(name), {OWNER, SM_USER})
		notice = self.notice(name, OWNER)
		self.assertEqual(
			(notice.link, notice.type, notice.document_name), (f"/jarvis/approvals/{name}", "Alert", name)
		)

	def test_question_on_a_sheet_is_not_notified_on_its_own(self):
		name = self.request(conversation=self.make_conv(), sheet="some-sheet")
		self.assertEqual(self.sync(name), set())

	def test_chat_question_follows_tagging(self):
		conv = self.make_conv()
		name = self.request(conversation=conv, source="Chat")
		self.assertEqual(self.sync(name), {OWNER})
		with as_user(OWNER):
			approval_reviewers.change_tag(name, SM_USER)
		self.assertEqual(self.sync(name), {OWNER, SM_USER})
		with as_user(OWNER):
			approval_reviewers.change_tag(name, SM_USER, remove=True)
		self.assertEqual(self.sync(name), {OWNER})

	def test_agent_review_reaches_only_the_named_reviewer(self):
		name = self.request(
			source="Agent Review",
			assessment_key=frappe.generate_hash(),
			assessment_evidence=json.dumps({"reviewer": OTHER}),
		)
		self.assertEqual(self.sync(name), {OTHER})

	def test_ticket_triage_needs_the_named_reviewer_to_read_the_ticket(self):
		from jarvis.chat.ticket_triage import AGENT, TICKET

		name = self.request(
			source="Ticket Triage",
			agent=AGENT,
			assessment_key=frappe.generate_hash(),
			assessment_evidence=json.dumps({"reviewer": OTHER, "ticket": "T-1"}),
		)
		real = frappe.has_permission
		readable = True

		def has_permission(doctype=None, *args, **kwargs):
			return readable if doctype == TICKET else real(doctype, *args, **kwargs)

		with patch.object(frappe, "has_permission", side_effect=has_permission):
			self.assertEqual(self.sync(name), {OTHER})
			self.assertEqual(self.notice(name, OTHER).link, f"/jarvis/ticket-triage?proposal={name}")
			readable = False
			self.assertEqual(self.sync(name), set())

	def test_wiki_page_reaches_reviewers_not_the_dropper_without_the_role(self):
		name = self.request(conversation=self.make_conv(), source="File Box Wiki")
		self.assertEqual(self.sync(name), {SM_USER})
		self.assertEqual(self.notice(name, SM_USER).link, f"/jarvis/approvals?wiki={name}")

	def test_wiki_page_stays_until_the_approved_write_lands(self):
		name = self.request(conversation=self.make_conv(), source="File Box Wiki")
		for status, apply_status, open_ in (
			("Approved", "Failed", True),
			("Approved", "Applying", True),
			("Approved", "Applied", False),
			("Pending", "Pending", True),
			("Rejected", "Pending", False),
		):
			frappe.db.set_value(AR, name, {"status": status, "apply_status": apply_status})
			frappe.db.commit()
			with self.subTest(status=status, apply_status=apply_status):
				self.assertEqual(self.sync(name), {SM_USER} if open_ else set())

	def test_intake_reaches_managers_and_the_rule_owner_on_the_desk(self):
		name = self.request(source="Intake")
		with patch("jarvis.intake.review._trigger_owner", return_value=NO_ACCESS):
			self.assertEqual(self.sync(name), {SM_USER, NO_ACCESS})
			self.assertEqual(self.notice(name, NO_ACCESS).link, f"/app/jarvis-approval-request/{name}")
		self.assertEqual(self.notice(name, SM_USER).link, f"/jarvis/approvals/{name}")

	def test_intake_rule_owned_by_administrator_does_not_bell_administrator(self):
		name = self.request(source="Intake")
		with patch("jarvis.intake.review._trigger_owner", return_value="Administrator"):
			self.assertEqual(self.sync(name), {SM_USER})
			self.assertNotIn("Administrator", channels.notified_users(AR, name))

	def test_count_plan_read_gate_applies(self):
		name = self.request(conversation=self.make_conv(), agent="cycle-count-planner-operator")
		with patch(
			"jarvis.chat.cycle_count_permissions.may_read_count_plan",
			side_effect=lambda doc, user, **kw: user == OWNER,
		):
			self.assertEqual(self.sync(name), {OWNER})

	def test_shared_chat_question_on_the_generic_board_is_nobodys(self):
		conv = self.make_conv()
		name = self.request(conversation=conv)
		with patch.object(sources, "is_collaborative", return_value=True):
			with patch("jarvis.chat.approvals_api.is_collaborative", return_value=True):
				self.assertEqual(self.sync(name), set())

	def test_access_functions_answer_for_a_named_user_as_for_the_session_user(self):
		from jarvis.chat.approvals_api import _may_act_on
		from jarvis.chat.operator_review import may_review

		conv = self.make_conv()
		doc = frappe._dict(assessment_evidence=json.dumps({"reviewer": OTHER}))
		for user in (OWNER, OTHER, SM_USER):
			with as_user(user):
				session = (_may_act_on(conv), may_review(doc))
			self.assertEqual((_may_act_on(conv, user), may_review(doc, user)), session, user)


class TestDelivery(NoticeCase):
	def held(self):
		return self.park(self.make_conv(), kind="file_box_held")

	def test_on_unless_the_site_config_says_no(self):
		self.assertTrue(trigger.enabled())
		for value, on in ((1, True), (0, False), ("0", False)):
			with patch.dict(frappe.conf, {"jarvis_approval_notices_enabled": value}):
				self.assertEqual(trigger.enabled(), on)

	def test_switched_off_nothing_is_queued_or_written(self):
		name = self.held()
		with patch.dict(frappe.conf, {"jarvis_approval_notices_enabled": 0}):
			with patch("frappe.enqueue") as enqueue:
				trigger.request_sync(PA, name)
			enqueue.assert_not_called()
			self.assertEqual(self.sync(name, PA), set())

	def test_one_notice_each_and_a_read_one_is_not_raised_again(self):
		name = self.held()
		self.sync(name, PA)
		log = channels.notice_name(PA, name, OWNER)
		frappe.db.set_value(LOG, log, "read", 1)
		frappe.db.commit()
		self.published.reset_mock()
		self.sync(name, PA)
		self.assertEqual(frappe.db.count(LOG, {"name": log}), 1)
		self.assertEqual(self.notice(name, OWNER, PA).read, 1)
		self.assertEqual(self.events("notice:new"), {})
		self.assertFalse(channels.add_bell(OWNER, PA, name, "again", "/jarvis"))

	def test_no_email_is_queued_and_the_title_is_escaped(self):
		before = frappe.db.count("Email Queue")
		name = self.request(conversation=self.make_conv())
		# Past the controller, which would sanitise it away before the notice sees it.
		frappe.db.set_value(AR, name, "title", "<img src=x onerror=1>", update_modified=False)
		frappe.db.commit()
		self.sync(name)
		self.assertEqual(frappe.db.count("Email Queue"), before)
		subject = self.notice(name, OWNER).subject
		self.assertNotIn("<img", subject)
		self.assertIn("&lt;img", subject)

	def test_preferences_and_frappes_own_switch_are_respected(self):
		name = self.held()
		with as_user(SM_USER):
			user_settings_api.update_my_settings(notify_manager_items=0)
		frappe.get_doc(
			{"doctype": "Notification Settings", "name": OWNER, "user": OWNER, "enabled": 0}
		).insert(ignore_permissions=True, ignore_if_duplicate=True)
		frappe.db.set_value("Notification Settings", OWNER, "enabled", 0)
		frappe.db.commit()
		self.assertEqual(self.sync(name, PA), set())

	def test_each_switch_governs_its_own_items_and_takes_back_their_bells(self):
		held = self.held()
		chat = self.request(conversation=self.make_conv(), source="Chat")
		review = self.request(
			source="Agent Review",
			assessment_key=frappe.generate_hash(),
			assessment_evidence=json.dumps({"reviewer": OTHER}),
		)
		for field, user, doctype, name in (
			("notify_my_chats", OWNER, AR, chat),
			("notify_my_documents", OWNER, PA, held),
			("notify_reviews", OTHER, AR, review),
			("notify_manager_items", SM_USER, PA, held),
		):
			with self.subTest(field=field):
				self.assertIn(user, self.sync(name, doctype))
				self.jobs.clear()
				with as_user(user):
					user_settings_api.update_my_settings(**{field: 0})
				frappe.db.commit()
				self.assertEqual([kwargs for _, kwargs in self.jobs], [{"user": user}])
				sweep.resync_user(user)
				self.assertNotIn(user, channels.notified_users(doctype, name))
				with as_user(user):
					user_settings_api.update_my_settings(**{field: 1})
				frappe.db.commit()
				self.assertIn(user, self.sync(name, doctype))

	def test_a_settings_column_not_migrated_yet_reads_as_on(self):
		with patch.object(frappe.db, "has_column", return_value=False):
			self.assertTrue(channels.wants(OWNER, sources.MY_CHATS))

	def test_preferences_default_on_and_are_saved(self):
		with as_user(OWNER):
			fresh = user_settings_api.get_my_settings()["data"]
			saved = user_settings_api.update_my_settings(notify_reviews=0)["data"]
		self.assertEqual((fresh["notify_my_chats"], fresh["notify_reviews"]), (1, 1))
		self.assertEqual((saved["notify_my_chats"], saved["notify_reviews"]), (1, 0))
		# In the database too: the payload reads the object, saved or not.
		self.assertEqual(frappe.db.get_value(SETTINGS, OWNER, "notify_reviews"), 0)

	def test_one_persons_failure_does_not_stop_the_others(self):
		name = self.held()
		real = channels.add_bell

		def add_bell(user, *args):
			if user == OWNER:
				raise RuntimeError("boom")
			return real(user, *args)

		with patch.object(channels, "add_bell", side_effect=add_bell):
			self.assertEqual(self.sync(name, PA), {SM_USER})

	def test_a_broken_access_check_leaves_the_notice_alone(self):
		name = self.held()
		self.sync(name, PA)
		with patch.object(sources, "may_answer", side_effect=RuntimeError("boom")):
			self.assertEqual(self.sync(name, PA), {OWNER, SM_USER})

	def test_a_card_whose_state_cannot_be_read_keeps_its_notice(self):
		name = self.park(self.make_conv())
		self.set_col(name, creation=frappe.utils.add_to_date(None, minutes=-11))
		self.assertEqual(self.sync(name, PA), {OWNER})
		fences = "jarvis.chat.agent_closure.expected_confirmation_fences"
		with patch(fences, side_effect=RuntimeError("db away")):
			self.assertEqual(self.sync(name, PA), {OWNER})
		self.assertEqual(self.events("notice:closed"), {})

	def test_a_repeated_failure_is_logged_once_and_names_the_item(self):
		name = self.held()
		with (
			patch.object(sources, "may_answer", side_effect=RuntimeError("boom")),
			patch("frappe.log_error") as log_error,
		):
			self.sync(name, PA)
			first = log_error.call_count
			self.sync(name, PA)
		self.assertGreater(first, 0)
		self.assertEqual(log_error.call_count, first)
		self.assertTrue(all(name in call.kwargs["message"] for call in log_error.call_args_list))

	def test_answered_while_notifying_ends_closed(self):
		name = self.held()
		real = channels.add_bell

		def add_bell(user, *args):
			self.set_col(name, status="Discarded")
			return real(user, *args)

		with patch.object(channels, "add_bell", side_effect=add_bell):
			self.assertEqual(self.sync(name, PA), set())

	def test_request_waits_for_the_commit_and_a_rollback_sends_nothing(self):
		name = self.held()
		with patch("frappe.enqueue") as enqueue:
			frappe.db.set_value(CONV, self.make_conv(), "title", "uncommitted")
			trigger.request_sync(PA, name)
			enqueue.assert_not_called()
			frappe.db.rollback()
			frappe.db.commit()
			enqueue.assert_not_called()

			frappe.db.sql(f"UPDATE `tab{PA}` SET summary='changed' WHERE name=%s", name)
			trigger.request_sync(PA, name)
			enqueue.assert_not_called()
			frappe.db.commit()
			enqueue.assert_called_once()
			self.assertEqual(enqueue.call_args.kwargs["item_name"], name)

	def test_a_burst_of_changes_queues_one_job_unless_one_is_running(self):
		first, second = self.held(), self.held()
		self.job_ids.clear()
		for name in (first, first, second):
			trigger.request_sync(PA, name)
		self.assertEqual(self.job_ids[0], self.job_ids[1])
		self.assertNotEqual(self.job_ids[0], self.job_ids[2])

		# A running job may have read the item already: the new change needs its own.
		running = {self.job_ids[0]}

		def status(job_id):
			return "started" if job_id in running else None

		with patch("frappe.utils.background_jobs.get_job_status", side_effect=status):
			for _ in range(2):
				self.job_ids.clear()
				trigger.request_sync(PA, first)
				self.assertNotIn(self.job_ids[0], running)
				running.add(self.job_ids[0])

	def test_a_queue_failure_never_reaches_the_caller(self):
		name = self.held()
		with patch("frappe.enqueue", side_effect=ConnectionError("redis down")):
			trigger.request_sync(PA, name)
			frappe.db.sql(f"UPDATE `tab{PA}` SET summary='changed' WHERE name=%s", name)
			trigger.request_sync(PA, name)
			frappe.db.commit()
		self.assertEqual(channels.notified_users(PA, name), set())
		self.jobs.clear()
		trigger.request_sync(PA, name)  # the queue is back
		self.assertEqual([kwargs["item_name"] for _, kwargs in self.jobs], [name])
