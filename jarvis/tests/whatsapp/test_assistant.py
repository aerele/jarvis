"""Who may write to the WhatsApp assistant, how they prove their phone, and its settings."""

import re
from datetime import UTC, datetime
from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from jarvis.exceptions import AdminAmbiguousError, AdminUnreachableError
from jarvis.permissions import JARVIS_ACCESS_ROLES
from jarvis.tests._role_guard import enforced_role_guards
from jarvis.tests.whatsapp.test_inbound import (
	BOSS,
	INBOUND_DT,
	MEENA,
	RAVI,
	RAVI_NUMBER,
	SETTINGS_DT,
	USER_DT,
	InboundCase,
	make_sender,
	make_user,
	message,
)
from jarvis.whatsapp import assistant_api, assistant_settings, inbound, senders, sync, verify

LIST_CALL = "jarvis.whatsapp.senders.client.set_allowed_senders"


def now_epoch() -> int:
	return int(datetime.now(UTC).timestamp())


class AssistantCase(InboundCase):
	"""These paths commit, so the rows are removed by hand."""

	def setUp(self):
		super().setUp()
		frappe.db.set_single_value(
			SETTINGS_DT, {"senders_pushed_hash": "", "senders_push_error": "", "cursor": 0}
		)
		frappe.db.commit()  # a refused change rolls back, and must not take these users with it

	def _cleanup(self):
		super()._cleanup()
		for doctype in (INBOUND_DT, USER_DT):
			frappe.db.delete(doctype)
		frappe.db.set_single_value(
			SETTINGS_DT,
			{
				"assistant_enabled": 0,
				"assistant_name": "",
				"assistant_aliases": "",
				"message_retention_days": 90,
				"business_number": "",
				"connected": 0,
				"cursor": 0,
				"last_error": "",
				"senders_pushed_hash": "",
				"senders_push_error": "",
			},
		)
		for user in (RAVI, MEENA, BOSS, "wa-none@example.com"):
			frappe.delete_doc("User", user, force=True, ignore_on_trash=True, delete_permanently=True)
		frappe.db.commit()

	def _as(self, user, fn, *args, **kwargs):
		frappe.set_user(user)
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def _sender(self, *fields):
		return frappe.db.get_value(USER_DT, RAVI_NUMBER, fields or "verified", as_dict=bool(fields))


class TestSenders(AssistantCase):
	def test_every_change_sends_admin_the_whole_list(self):
		with patch(LIST_CALL) as call:
			state = self._as(BOSS, assistant_api.add_sender, "+91 99999-00001", RAVI)
			self.assertEqual(call.call_args.args, ([RAVI_NUMBER],))
			self.assertEqual(state["push"], {"pending": False, "error": ""})
			self.assertEqual(
				[(s["number"], s["user"], s["verified"], s["can_use"]) for s in state["senders"]],
				[(RAVI_NUMBER, RAVI, 0, True)],
			)
			self._as(BOSS, assistant_api.set_sender_enabled, RAVI_NUMBER, 0)
			self.assertEqual(call.call_args.args, ([],))
			self._as(BOSS, assistant_api.set_sender_enabled, RAVI_NUMBER, 1)
			self._as(BOSS, assistant_api.remove_sender, RAVI_NUMBER)
			self.assertEqual(call.call_args.args, ([],))
			self.assertEqual(call.call_count, 4)

	def test_a_failed_push_keeps_the_removal_and_the_cron_sends_it_later(self):
		with patch(LIST_CALL):
			senders.add(RAVI_NUMBER, RAVI)
		frappe.db.set_value(USER_DT, RAVI_NUMBER, "verified", 1)
		waiting = inbound.record(message())
		with patch(LIST_CALL, side_effect=AdminUnreachableError("admin is down")):
			state = self._as(BOSS, assistant_api.remove_sender, RAVI_NUMBER)
		frappe.db.rollback()  # what stands now was committed
		self.assertEqual(state["senders"], [])
		self.assertTrue(state["push"]["pending"])
		self.assertIn("admin is down", state["push"]["error"])
		self.assertIsNone(inbound.record(message("wamid.LATE")))
		self.assertEqual(frappe.db.get_value(INBOUND_DT, waiting, ["state", "text"]), ("Ignored", ""))
		with patch(LIST_CALL) as call:
			self.assertTrue(senders.push())
			self.assertTrue(senders.push())
		call.assert_called_once_with([])
		self.assertEqual(senders.push_state(), {"pending": False, "error": ""})

	def test_a_change_made_during_a_push_is_not_taken_as_sent(self):
		make_sender(RAVI_NUMBER, RAVI)

		def meanwhile(numbers):
			make_sender("919999900003", MEENA)

		with patch(LIST_CALL, side_effect=meanwhile):
			senders.push()
		self.assertTrue(senders.push_state()["pending"])

	def test_a_push_that_timed_out_may_have_landed_so_the_old_list_is_sent_again(self):
		timeout = AdminAmbiguousError("read timed out")
		with patch(LIST_CALL, side_effect=timeout):
			senders.add(RAVI_NUMBER, RAVI)
		with patch(LIST_CALL) as call:
			senders.remove(RAVI_NUMBER)
			call.assert_called_once_with([])
			senders.add(RAVI_NUMBER, RAVI)
		with patch(LIST_CALL, side_effect=timeout):
			senders.update(RAVI_NUMBER, enabled=0)
		with patch(LIST_CALL) as call:
			senders.update(RAVI_NUMBER, enabled=1)
			call.assert_called_once_with([RAVI_NUMBER])

	def test_a_removal_still_waiting_survives_a_new_connection(self):
		with patch(LIST_CALL):
			senders.add(RAVI_NUMBER, RAVI)
		with patch(LIST_CALL, side_effect=AdminUnreachableError("down")):
			senders.remove(RAVI_NUMBER)
		account = {"status": "Active", "display_phone_number": "+91 80000 00000"}
		with patch("jarvis.whatsapp.sync.client.get_status", return_value={"accounts": [account]}):
			sync.refresh_status()
		with patch(LIST_CALL) as call:
			self.assertTrue(senders.push())
		call.assert_called_once_with([])

	def test_the_list_is_sent_again_after_a_reconnect_no_check_saw_as_disconnected(self):
		account = {"status": "Active", "display_phone_number": "+91 80000 00000"}
		with patch(LIST_CALL):
			senders.add(RAVI_NUMBER, RAVI)
		for pending_since, calls in ((None, 0), (now_datetime(), 1)):
			frappe.db.set_single_value(SETTINGS_DT, {"connected": 1, "connect_pending_since": pending_since})
			with patch("jarvis.whatsapp.sync.client.get_status", return_value={"accounts": [account]}):
				sync.refresh_status()
			with patch(LIST_CALL) as call:
				senders.push()
			self.assertEqual(call.call_count, calls)

	def test_a_site_that_never_listed_a_number_makes_no_call(self):
		with patch(LIST_CALL) as call:
			self.assertTrue(senders.push())
		call.assert_not_called()

	def test_a_user_who_is_disabled_leaves_the_list(self):
		make_sender(RAVI_NUMBER, RAVI)
		self.assertEqual(senders.allowed_numbers(), [RAVI_NUMBER])
		frappe.db.set_value("User", RAVI, "enabled", 0)
		self.assertEqual(senders.allowed_numbers(), [])

	def test_a_user_who_lost_jarvis_access_leaves_the_list(self):
		make_sender(RAVI_NUMBER, RAVI)
		user = frappe.get_doc("User", RAVI)
		user.set("roles", [r for r in user.roles if r.role not in JARVIS_ACCESS_ROLES])
		user.save(ignore_permissions=True)
		self.assertFalse(senders.is_linkable(RAVI))
		self.assertEqual(senders.allowed_numbers(), [])
		self.assertFalse(self._as(BOSS, assistant_api.get_assistant)["senders"][0]["can_use"])

	def test_the_list_asks_once_for_everyone_and_agrees_with_the_single_check(self):
		make_user(MEENA, "Sales User")
		people = {RAVI, MEENA, BOSS, "Administrator", "Guest", "nobody@example.com"}
		self.assertEqual(senders.linkable(people), {u for u in people if senders.is_linkable(u)})
		self.assertEqual(senders.linkable(set()), set())
		make_sender(RAVI_NUMBER, RAVI)
		make_sender("919999900002", BOSS)
		self.addCleanup(frappe.db.delete, USER_DT, {"name": "919999900002"})
		with patch.object(senders, "is_linkable") as one_by_one:
			state = self._as(BOSS, assistant_api.get_assistant)
		one_by_one.assert_not_called()
		self.assertEqual([s["can_use"] for s in state["senders"]], [True, True])

	def test_only_a_real_jarvis_user_can_be_linked(self):
		make_user(MEENA, "Sales User")
		frappe.db.commit()
		for user in ("Administrator", "Guest", MEENA, "nobody@example.com"):
			with self.subTest(user), patch(LIST_CALL) as call:
				self.assertRaises(frappe.ValidationError, senders.add, RAVI_NUMBER, user)
				call.assert_not_called()
		found = [u["name"] for u in self._as(BOSS, assistant_api.search_users, "wa-")]
		self.assertIn(RAVI, found)
		self.assertNotIn(MEENA, found)

	def test_a_number_can_be_turned_off_after_its_user_left(self):
		make_sender(RAVI_NUMBER, RAVI)
		frappe.db.set_value("User", RAVI, "enabled", 0)
		with patch(LIST_CALL):
			senders.update(RAVI_NUMBER, enabled=0)
			self.assertRaises(frappe.ValidationError, senders.update, RAVI_NUMBER, enabled=1)

	def test_a_new_user_must_verify_again_and_gets_no_old_messages(self):
		make_sender(RAVI_NUMBER, RAVI, code_hash="x", code_attempts=2)
		old = inbound.record(message())
		with patch(LIST_CALL):
			self._as(BOSS, assistant_api.set_sender_user, RAVI_NUMBER, MEENA)
		row = self._sender("user", "verified", "code_hash", "code_attempts")
		self.assertEqual(row, {"user": MEENA, "verified": 0, "code_hash": None, "code_attempts": 0})
		self.assertEqual(frappe.db.get_value(INBOUND_DT, old, ["user", "state"]), (RAVI, "Ignored"))

	def test_bad_and_repeated_numbers_are_refused(self):
		make_sender(RAVI_NUMBER, RAVI)
		for number in ("+91 99999 00001", "99999 00001", "hello"):
			with self.subTest(number), patch(LIST_CALL):
				with self.assertRaises(frappe.ValidationError):
					self._as(BOSS, assistant_api.add_sender, number, MEENA)

	def test_the_list_has_a_limit(self):
		make_sender(RAVI_NUMBER, RAVI)
		with patch.object(senders, "MAX_SENDERS", 1), patch(LIST_CALL):
			self.assertRaises(frappe.ValidationError, senders.add, "919999900003", MEENA)

	def test_deleting_a_user_removes_their_number_and_messages(self):
		make_sender(RAVI_NUMBER, RAVI)
		inbound.record(message())
		self.assertIn(
			"jarvis.whatsapp.senders.on_user_trash", frappe.get_hooks("doc_events")["User"]["on_trash"]
		)
		senders.on_user_trash(frappe.get_doc("User", RAVI))
		self.assertFalse(frappe.db.exists(USER_DT, RAVI_NUMBER))
		self.assertEqual(frappe.db.count(INBOUND_DT), 0)
		self.assertFalse(frappe.db.exists("Deleted Document", {"deleted_doctype": USER_DT}))

	def test_a_user_who_is_no_manager_cannot_manage(self):
		calls = (
			(assistant_api.get_assistant,),
			(assistant_api.save_assistant,),
			(assistant_api.search_users,),
			(assistant_api.add_sender, "+919999900003", RAVI),
			(assistant_api.set_sender_enabled, RAVI_NUMBER, 1),
			(assistant_api.set_sender_user, RAVI_NUMBER, RAVI),
			(assistant_api.remove_sender, RAVI_NUMBER),
			(assistant_api.retry_push,),
		)
		for fn, *args in calls:
			with (
				self.subTest(fn.__name__),
				enforced_role_guards(),
				self.assertRaises(frappe.PermissionError),
			):
				self._as(RAVI, fn, *args)


class TestCode(AssistantCase):
	def setUp(self):
		super().setUp()
		make_sender(RAVI_NUMBER, RAVI, verified=0)

	def _code(self) -> str:
		return self._as(RAVI, assistant_api.create_code, RAVI_NUMBER)["code"]

	def _say(self, text, **over):
		return inbound.record(
			message(f"wamid.{frappe.generate_hash()}", text=text, **{"timestamp": now_epoch(), **over})
		)

	def _state(self) -> str:
		return self._as(RAVI, assistant_api.my_numbers)["numbers"][0]["state"]

	def test_the_code_sent_from_the_phone_verifies_it_and_is_never_stored(self):
		self.assertEqual(self._state(), "none")
		code = self._code()
		self.assertTrue(re.fullmatch(r"[0-9]{6}", code))
		self.assertEqual(self._state(), "pending")
		self.assertIsNone(self._say(f" {code[:3]} {code[3:]} "))
		self.assertEqual(self._state(), "verified")
		self.assertIsNone(self._say(code))  # sent twice
		self.assertEqual(frappe.db.count(INBOUND_DT), 0)
		self.assertTrue(self._say("Priya, invoice ABC"))

	def test_only_the_linked_user_gets_a_code(self):
		make_user(BOSS, "System Manager")
		for user in (BOSS, MEENA):
			with self.subTest(user), self.assertRaises(frappe.ValidationError):
				self._as(user, assistant_api.create_code, RAVI_NUMBER)
			self.assertEqual(self._as(user, assistant_api.my_numbers)["numbers"], [])

	def test_a_user_without_jarvis_access_gets_nothing(self):
		make_user("wa-none@example.com", "Sales User")
		frappe.db.commit()  # the refused calls roll back
		for fn, *args in ((assistant_api.my_numbers,), (assistant_api.create_code, RAVI_NUMBER)):
			with self.subTest(fn.__name__), self.assertRaises(frappe.PermissionError):
				self._as("wa-none@example.com", fn, *args)

	def test_nothing_a_manager_reads_holds_the_code(self):
		code = self._code()
		stored = self._sender("code_hash").code_hash
		self.assertNotIn(code, stored)
		state = str(self._as(BOSS, assistant_api.get_assistant))
		self.assertNotIn(stored, state)
		self.assertNotIn("code", state)

	def test_an_expired_code_is_refused_but_one_sent_in_time_and_pulled_late_works(self):
		code = self._code()
		frappe.db.set_value(USER_DT, RAVI_NUMBER, "code_expires_at", add_to_date(now_datetime(), minutes=-5))
		self.assertEqual(self._state(), "expired")
		self._say(code)
		self.assertFalse(self._sender())
		self._say(code, timestamp=now_epoch() - 600)
		self.assertTrue(self._sender())

	def test_wrong_codes_lock_it_and_a_new_code_unlocks_it(self):
		code = self._code()
		wrong = "111111" if code != "111111" else "222222"
		for _ in range(verify.MAX_ATTEMPTS):
			self._say(wrong)
		self.assertEqual(self._state(), "locked")
		self._say(code)
		self.assertFalse(self._sender())
		self._say(self._code())
		self.assertTrue(self._sender())

	def test_ordinary_messages_do_not_use_up_attempts(self):
		self._code()
		for text in ("hello", "invoice 123456 please", "12345", ""):
			self.assertIsNone(self._say(text))
		self.assertEqual(self._sender("code_attempts").code_attempts, 0)
		self.assertEqual(frappe.db.count(INBOUND_DT), 0)

	def test_no_code_for_a_number_that_is_off_or_verified(self):
		for over in ({"enabled": 0}, {"verified": 1}):
			make_sender(RAVI_NUMBER, RAVI, **{"verified": 0, **over})
			with self.subTest(over), self.assertRaises(frappe.ValidationError):
				self._code()

	def test_the_code_works_while_the_assistant_is_off(self):
		frappe.db.set_single_value(SETTINGS_DT, "assistant_enabled", 0)
		self._say(self._code())
		self.assertTrue(self._sender())


class TestPull(AssistantCase):
	def _pull(self, *items):
		page = {"items": list(items), "next_seq": 9}
		order = []
		with (
			patch("jarvis.whatsapp.sync.client.pull_events", return_value=page),
			patch(
				"jarvis.whatsapp.sync.client.ack_events",
				side_effect=lambda seq: (frappe.db.rollback(), order.append(frappe.db.count(INBOUND_DT))),
			),
		):
			sync.pull()
		return order

	def test_messages_are_committed_before_the_ack(self):
		make_sender(RAVI_NUMBER, RAVI)
		self.assertEqual(self._pull(message()), [1])

	def test_messages_that_share_a_seq_are_all_stored_and_a_repeat_is_not(self):
		make_sender(RAVI_NUMBER, RAVI)
		first, second = message("wamid.1"), message("wamid.2")
		self.assertEqual(self._pull(first, second, first), [2])

	def test_a_bad_message_is_skipped_and_its_text_is_not_logged(self):
		make_sender(RAVI_NUMBER, RAVI)
		title = "whatsapp sync: message skipped"
		frappe.db.delete("Error Log", {"method": title})
		secret = "Priya, my salary is SECRET-TEXT"
		bad = [
			message("wamid." + "x" * 300, text=secret),
			message("wamid.B", text=secret, type="y" * 300),
			message("wamid.C", number="", text=secret),
			message("wamid.D", text=secret + "\ud800"),
		]
		self.assertEqual(self._pull(*bad, message("wamid.GOOD")), [1])
		self.assertEqual(frappe.get_all(INBOUND_DT, pluck="wamid"), ["wamid.GOOD"])
		logs = frappe.get_all("Error Log", filters={"method": title}, pluck="error")
		self.assertEqual(len(logs), len(bad))
		self.assertNotIn("SECRET-TEXT", str(logs))

	def test_a_database_failure_undoes_the_page_so_it_comes_again(self):
		make_sender(RAVI_NUMBER, RAVI)
		frappe.db.commit()
		failure = frappe.QueryDeadlockError("deadlock")
		with patch("jarvis.whatsapp.inbound._insert", side_effect=failure):
			self.assertEqual(self._pull(message()), [])
		self.assertEqual(frappe.db.get_single_value(SETTINGS_DT, "cursor"), 0)

	def test_a_new_connection_keeps_the_number_and_sends_the_list_again(self):
		make_sender(RAVI_NUMBER, RAVI)
		with patch(LIST_CALL):
			senders.push()
		account = {"status": "Active", "display_phone_number": "+91 80000 00000"}
		with patch("jarvis.whatsapp.sync.client.get_status", return_value={"accounts": [account]}):
			sync.refresh_status()
			self.assertTrue(senders.push_state()["pending"])
			with patch(LIST_CALL):
				senders.push()
			sync.refresh_status()
		self.assertFalse(senders.push_state()["pending"])
		self.assertEqual(self._as(RAVI, assistant_api.my_numbers)["business_number"], "+91 80000 00000")
		frappe.db.set_single_value(SETTINGS_DT, "connected", 0)
		self.assertEqual(self._as(RAVI, assistant_api.my_numbers)["business_number"], "")


class TestSettings(AssistantCase):
	def _save(self, **over):
		values = {"enabled": 1, "name": "Priya", "aliases": "", "message_retention_days": 30, **over}
		return self._as(BOSS, assistant_api.save_assistant, **values)

	def test_a_save_without_the_switch_leaves_it_as_it_is(self):
		self._save()
		frappe.db.set_single_value(SETTINGS_DT, "assistant_enabled", 0)  # someone else turned it off
		form = {"name": "Priya", "aliases": "", "message_retention_days": 30}
		self.assertFalse(self._as(BOSS, assistant_api.save_assistant, **form)["enabled"])

	def test_names_in_any_script_are_accepted(self):
		for name in ("Priya", "பிரியா", "प्रिया", "بريا", "小美", "Anne-Marie", "R2 D2"):
			with self.subTest(name):
				self.assertEqual(self._save(name=f"  {name} ")["name"], name)

	def test_bad_settings_are_refused(self):
		bad = (
			{"name": ""},
			{"name": "   "},
			{"name": "P"},
			{"name": "x" * 41},
			{"name": "123"},
			{"name": "<b>Priya</b>"},
			{"name": "Priya%"},
			{"aliases": "Pri\n!!"},
			{"aliases": "\n".join(f"Name{i}" for i in range(11))},
			{"message_retention_days": -1},
			{"message_retention_days": 0},
			{"message_retention_days": 99999},
		)
		for over in bad:
			with self.subTest(over), self.assertRaises(frappe.ValidationError):
				self._save(**over)

	def test_saving_keeps_the_event_cursor(self):
		frappe.db.set_single_value(SETTINGS_DT, "cursor", 42)
		state = self._save(aliases="Pria\npriya\n\nPRIA\nபிரியா")
		self.assertEqual(state["aliases"], "Pria\nபிரியா")
		self.assertEqual((state["enabled"], state["message_retention_days"]), (True, 30))
		self.assertEqual(frappe.db.get_single_value(SETTINGS_DT, "cursor"), 42)

	def test_desk_checks_the_same_rules(self):
		doc = frappe.get_single(SETTINGS_DT)
		doc.update({"assistant_enabled": 1, "assistant_name": ""})
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_it_warns_about_a_customer_or_colleague_with_that_name(self):
		frappe.db.set_value("User", MEENA, "first_name", "Meenakshi")
		self.assertEqual(
			self._save(name="meenakshi")["name_clashes"], [{"name": "meenakshi", "with": "User"}]
		)
		self.assertEqual(self._save(name="Meenaksh")["name_clashes"], [])
		frappe.get_doc(
			{"doctype": "Customer", "customer_name": "Zubeda Traders", "customer_type": "Company"}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		self.addCleanup(frappe.db.delete, "Customer", {"customer_name": "Zubeda Traders"})
		clashes = self._save(name="Zubeda")["name_clashes"]
		self.assertEqual(clashes, [{"name": "Zubeda", "with": "Customer"}])


class TestPurge(AssistantCase):
	def test_a_message_left_waiting_loses_its_text_after_a_day(self):
		make_sender(RAVI_NUMBER, RAVI)
		day = 86400
		old = inbound.record(message("wamid.OLD", timestamp=now_epoch() - 2 * day))
		used = inbound.record(message("wamid.USED", timestamp=now_epoch() - 2 * day))
		frappe.db.set_value(INBOUND_DT, used, "state", "Handled")
		fresh = inbound.record(message("wamid.NEW", timestamp=now_epoch()))
		inbound.purge_old()
		self.assertEqual(frappe.db.get_value(INBOUND_DT, old, ["state", "text"]), ("Ignored", ""))
		for kept in (used, fresh):
			self.assertTrue(frappe.db.get_value(INBOUND_DT, kept, "text"))

	def test_old_messages_are_deleted_for_good(self):
		make_sender(RAVI_NUMBER, RAVI)
		day = 86400
		inbound.record(message("wamid.OLD", timestamp=now_epoch() - 91 * day))
		inbound.record(message("wamid.NEW", timestamp=now_epoch() - 89 * day))
		# A site that never saved the setting has no value at all.
		frappe.db.delete("Singles", {"doctype": SETTINGS_DT, "field": "message_retention_days"})
		frappe.clear_document_cache(SETTINGS_DT, SETTINGS_DT)
		self.assertEqual(assistant_settings.retention_days(), 90)
		with patch.object(inbound, "_PURGE_BATCH", 1):
			inbound.purge_old()
		self.assertEqual(frappe.get_all(INBOUND_DT, pluck="wamid"), ["wamid.NEW"])
		self.assertFalse(frappe.db.exists("Deleted Document", {"deleted_doctype": INBOUND_DT}))
