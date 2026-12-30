"""Approval Board notices (#3226): the board's own actions keep them current.

Each test drives the real create or answer path with the switch on, then runs the
jobs it queued, as a worker would."""

from __future__ import annotations

import ast
import pathlib
import re
from unittest.mock import patch

import frappe

import jarvis
from jarvis import api
from jarvis.chat import approval_reviewers, approvals_api, chat_asks, held_sheets, held_writes
from jarvis.chat.pending_actions import _store
from jarvis.intake import review
from jarvis.notifications import channels, sweep, trigger
from jarvis.tests._pending_action_helpers import CONV, OTHER, OWNER, PA, SM_USER, as_user
from jarvis.tests.test_notifications import AR, LOG, NoticeCase
from jarvis.tests.test_wiki_write_review import _ARGS, _funnel

OFF_SWITCH = {"jarvis_approval_notices_enabled": 0}


class WiredCase(NoticeCase):
	def setUp(self):
		super().setUp()
		self._clear_cutoff()
		self.addCleanup(self._clear_cutoff)

	def _clear_cutoff(self):
		frappe.db.rollback()
		frappe.defaults.clear_default(key=sweep.SINCE, parent="__default")
		frappe.db.delete(LOG, {"subject": ["like", "Approval needed:%"]})
		frappe.db.commit()

	def drain(self):
		frappe.db.commit()
		jobs, self.jobs = self.jobs, []
		for method, kwargs in jobs:
			frappe.get_attr(method)(**kwargs)

	def who(self, name, doctype=AR):
		self.drain()
		return channels.notified_users(doctype, name) & {OWNER, SM_USER}

	def held(self, conversation=None):
		return self.park(conversation or self.make_conv(), kind="file_box_held")


class TestRequestActions(WiredCase):
	def test_insert_dismiss_restore_decide_and_delete(self):
		name = self.request()
		self.assertEqual(self.who(name), {SM_USER})
		with as_user(SM_USER):
			approvals_api.dismiss_approval(name)
		self.assertEqual(self.who(name), set())
		with as_user(SM_USER):
			approvals_api.restore_approval(name)
		self.assertEqual(self.who(name), {SM_USER})
		with as_user(SM_USER):
			approvals_api.decide(name, "Stores", 1)
		self.assertEqual(self.who(name), set())

		other = self.request()
		self.assertEqual(self.who(other), {SM_USER})
		frappe.delete_doc(AR, other, ignore_permissions=True, force=True)
		self.assertEqual(self.who(other), set())

	def test_tagging_and_an_answer_typed_in_the_chat(self):
		conv = self.make_conv()
		name = self.request(conversation=conv, source="Chat")
		approval_reviewers.notices.approval_changed(name)
		self.assertEqual(self.who(name), {OWNER})
		with as_user(OWNER):
			approval_reviewers.change_tag(name, SM_USER)
		self.assertEqual(self.who(name), {OWNER, SM_USER})
		with as_user(OWNER):
			approval_reviewers.change_tag(name, SM_USER, remove=True)
		self.assertEqual(self.who(name), {OWNER})
		with as_user(OWNER):
			chat_asks.resolve_on_user_message(conv)
		self.assertEqual(self.who(name), set())

	def test_wiki_page_survives_a_failed_write_and_closes_on_retry_or_reject(self):
		conv = self.make_conv()
		name = api._propose_file_box_wiki_write(dict(_ARGS), conv)["approval"]
		self.requests.append(name)
		self.assertEqual(self.who(name), {SM_USER})
		refused = [{"slug": _ARGS["slug"], "ok": False, "reason": "page_full"}]
		with _funnel(result=refused), as_user(SM_USER):
			approvals_api.approve_wiki_write(name)
		self.assertEqual(self.who(name), {SM_USER})
		with _funnel(), as_user(SM_USER):
			approvals_api.retry_wiki_write(name)
		self.assertEqual(self.who(name), set())

		second = api._propose_file_box_wiki_write({**_ARGS, "slug": "party-other-co"}, conv)["approval"]
		self.requests.append(second)
		self.assertEqual(self.who(second), {SM_USER})
		with as_user(SM_USER):
			approvals_api.reject_wiki_write(second)
		self.assertEqual(self.who(second), set())

	def test_ticket_triage_reject(self):
		from jarvis.chat import ticket_triage

		name = self.request(source="Ticket Triage")
		channels.add_bell(OWNER, AR, name, "t", "/jarvis")
		doc = frappe.get_doc(AR, name)
		context = (None, doc, None, {"reviewer": OWNER}, None)
		with (
			patch.object(ticket_triage, "_proposal_context", return_value=context),
			patch.object(ticket_triage, "_require_reviewer"),
			as_user(OWNER),
		):
			ticket_triage.reject_ticket_triage_proposal(name)
		self.assertEqual(self.who(name), set())

	def test_intake_settle_and_its_old_bell(self):
		name = self.request(source="Intake")
		self.assertIn(SM_USER, self.who(name))
		doc = frappe.get_doc(AR, name)
		with patch.object(review, "_unshare"):
			review._settle(doc, "Rejected", "not ours")
		self.assertEqual(self.who(name), set())
		with patch.object(review, "_reviewers", return_value=[OWNER]):
			with patch("jarvis.intake.notify.review_needed") as bell:
				review._bell_reviewers(doc, "a.pdf")
				bell.assert_not_called()
				with patch.dict(frappe.conf, OFF_SWITCH):
					review._bell_reviewers(doc, "a.pdf")
				bell.assert_called_once()

	def test_a_question_is_not_notified_before_it_joins_its_sheet(self):
		conv = self.make_conv()
		made = []

		def create(*_args, **_kwargs):
			made.append(self.request(conversation=conv))
			return {"ok": True, "data": {}}

		def link(_conversation, names):
			self.assertEqual(self.jobs, [], "queued before the question joined its sheet")
			frappe.db.set_value(AR, names[0], "sheet", "a-sheet", update_modified=False)
			frappe.db.commit()
			return "a-sheet"

		with (
			patch("jarvis.api.dispatch_confirmed", side_effect=create),
			patch.object(held_sheets.held_edit, "created_refs", side_effect=lambda *a: [(AR, made[0])]),
			patch.object(held_sheets, "link_to_sheet", side_effect=link),
		):
			held_sheets.file_questions("create_doc", {}, conv)
		self.assertEqual(self.who(made[0]), set())
		self.assertNotIn(OWNER, self.events("notice:new"))


class TestPendingActionActions(WiredCase):
	def test_held_record_is_notified_when_parked_and_closed_when_it_ends(self):
		name = self.held()
		# park() has already committed: the job may not wait for a next commit.
		self.assertTrue(self.jobs)
		self.assertEqual(self.who(name, PA), {OWNER, SM_USER})
		_store._terminal_update(name, ["Pending"], "Discarded", reason_code="cancelled")
		self.assertEqual(self.who(name, PA), set())

	def test_deleting_the_chat_closes_its_held_record(self):
		conv = self.make_conv()
		name = self.held(conv)
		self.assertEqual(self.who(name, PA), {OWNER, SM_USER})
		frappe.delete_doc(CONV, conv, ignore_permissions=True, force=True)
		self.assertEqual(self.who(name, PA), set())

	def test_a_sheet_is_notified_when_sealed(self):
		from jarvis.chat import held_sheet_seal

		conv = self.make_conv()
		name = self.held(conv)
		self.set_col(name, kind="file_box_sheet", collecting=1, record_count=1)
		self.jobs.clear()
		_store.lock_conversation(conv)
		held_sheet_seal._seal_locked(frappe._dict(self.row(name)))
		frappe.db.rollback()  # a later failure in the same request must not drop it
		self.assertTrue(self.jobs)
		self.assertEqual(self.who(name, PA), {OWNER, SM_USER})

	def test_a_users_own_chat_card_is_left_to_the_sweep(self):
		self.park(self.make_conv())
		self.assertEqual(self.jobs, [])

	def test_the_old_file_box_bell_is_replaced_only_while_on(self):
		def old_bells():
			return frappe.db.count(LOG, {"for_user": OWNER, "subject": ["like", "Approval needed: Old%"]})

		held_writes._notify(OWNER, self.make_conv(), "Old bell check", "x")
		self.assertEqual(old_bells(), 0)
		with patch.dict(frappe.conf, OFF_SWITCH):
			held_writes._notify(OWNER, self.make_conv(), "Old bell check", "x")
		self.assertEqual(old_bells(), 1)

	def test_a_lost_role_or_a_disabled_account_takes_the_notices(self):
		name = self.held()
		self.assertEqual(self.who(name, PA), {OWNER, SM_USER})
		frappe.get_doc("User", SM_USER).remove_roles("System Manager")
		self.assertEqual(self.who(name, PA), {OWNER})
		user = frappe.get_doc("User", OWNER)
		user.enabled = 0
		user.save(ignore_permissions=True)
		self.assertEqual(self.who(name, PA), set())

	def test_switched_off_the_board_queues_nothing(self):
		with patch.dict(frappe.conf, OFF_SWITCH):
			self.request()
			self.held()
			frappe.db.commit()
		self.assertEqual(self.jobs, [])


class TestSweep(WiredCase):
	def since(self, **delta):
		frappe.db.set_default(sweep.SINCE, str(frappe.utils.add_to_date(None, **delta)))
		frappe.db.commit()

	def test_items_from_before_the_first_run_are_never_raised(self):
		old = self.held()
		self.jobs.clear()
		frappe.db.commit()
		sweep.run()
		self.assertEqual(channels.notified_users(PA, old), set())
		new = self.held()
		self.jobs.clear()
		self.published.reset_mock()
		sweep.run()
		self.assertEqual(channels.notified_users(PA, new) & {OWNER, SM_USER}, {OWNER, SM_USER})
		self.assertEqual(channels.notified_users(PA, old), set())
		self.assertFalse(any(event["toast"] for event in self.events("notice:new").values()))

	def test_an_old_item_nobody_was_told_about_is_not_checked_forever(self):
		self.since(days=-90)
		old, recent, told = self.held(), self.held(), self.held()
		channels.add_bell(OTHER, PA, told, "Told", "/jarvis/approvals")
		self.jobs.clear()
		for name, days in ((old, -31), (recent, -29), (told, -60)):
			self.set_col(name, creation=frappe.utils.add_to_date(None, days=days))
		frappe.db.commit()
		with patch.object(sweep, "_sync_one") as check:
			sweep.run()
		checked = {call.args[1] for call in check.call_args_list}
		self.assertEqual(checked & {old, recent, told}, {recent, told})

	def test_it_bells_an_old_chat_card_and_closes_what_was_missed(self):
		self.since(hours=-1)
		card = self.park(self.make_conv())
		self.set_col(card, creation=frappe.utils.add_to_date(None, minutes=-11))
		sweep.run()
		self.assertEqual(channels.notified_users(PA, card), {OWNER})
		self.set_col(card, status="Discarded")
		sweep.run()
		self.assertEqual(channels.notified_users(PA, card), set())

	def test_switching_off_forgets_the_cutoff(self):
		sweep.run()
		self.assertTrue(frappe.db.get_default(sweep.SINCE))
		with patch.dict(frappe.conf, OFF_SWITCH):
			sweep.run()
		self.assertFalse(frappe.db.get_default(sweep.SINCE))

	def test_a_long_list_is_worked_through_in_turns(self):
		items = {(PA, "a"), (PA, "b"), (PA, "c")}
		frappe.cache.delete_value("jarvis_approval_notices_cursor:test")
		with patch.object(sweep, "BATCH", 2):
			turns = [[name for _, name in sweep._window(items, "test")] for _ in range(3)]
		self.assertEqual(turns, [["a", "b"], ["c"], ["a", "b"]])


class TestEveryStatusWriteTellsTheNotices(WiredCase):
	"""Most board writes are raw SQL, which runs no document hook. A new one must
	call ``notices`` or be listed here with why it need not."""

	EXEMPT = {
		("chat/approvals_api.py", "decide"): "run_method('on_update') reaches the hook",
		("chat/approval_reviewers.py", "decide_pending"): "called by decide",
		("chat/approvals_api.py", "approve_wiki_write"): "_land_and_record calls it",
		("chat/held_sheets.py", "_close_if_stopped"): "only inside hold(), before any notice",
		("chat/held_sheet_seal.py", "close_ended"): "sheet questions have no notice of their own",
		("chat/pending_actions/_sheet.py", "_write_answers"): "sheet questions, as above",
	}
	# A call, not a mention in a comment.
	TELLS = re.compile(r"^[^#\n]*\bnotices\.(approval_changed|action_changed|request_sync)\(", re.M)
	# The status must be in the SET part: many writes only filter on it.
	WRITE = re.compile(
		r"update `tab(jarvis approval request|\{approval\}|\{ar\})` set "
		r"(?:(?! where )[^;]){0,400}?(?<![a-z_])status\s*="
		r"|doctype\((approval|ar)\).{0,900}?update\((a|ar)\).{0,400}?\.set\((a|ar)\.status"
		r"|set_value\(\s*(\"jarvis approval request\"|ar|approval)\s*,[^)]{0,200}?\"status\""
	)

	def test_pin(self):
		root = pathlib.Path(jarvis.__file__).parent
		found = {}
		for path in root.rglob("*.py"):
			relative = path.relative_to(root).as_posix()
			if relative.startswith(("tests/", "patches/")) or relative == "chat/dev_seed.py":
				continue
			source = path.read_text()
			body = ast.parse(source).body
			methods = [item for node in body if isinstance(node, ast.ClassDef) for item in node.body]
			for node in body + methods:
				if not isinstance(node, ast.FunctionDef):
					continue
				text = ast.get_source_segment(source, node)
				# Join adjacent string pieces so a split statement reads as one.
				flat = re.sub(r'"\s*\n\s*f?"', "", text).lower()
				flat = re.sub(r'"""\s*', "", re.sub(r"[ \t\n]+", " ", flat))
				if self.WRITE.search(flat):
					found[(relative, node.name)] = bool(self.TELLS.search(text))
		silent = {key for key, tells in found.items() if not tells}
		self.assertEqual(silent - set(self.EXEMPT), set(), "a status write that tells no notice")
		self.assertEqual(set(self.EXEMPT) - set(found), set(), "stale exemption")
		self.assertGreater(len(found), 10, "the pattern stopped matching")
