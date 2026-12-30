"""The crons that keep the tenant true to admin when nobody has the pane open."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from jarvis.exceptions import (
	AdminAuthError,
	AdminContractError,
	AdminRateLimitedError,
	AdminUnreachableError,
	AdminValidationError,
)
from jarvis.whatsapp import api, recheck, sync
from jarvis.whatsapp.assistant import reply

SETTINGS_DT = "Jarvis WhatsApp Settings"
MESSAGE_DT = "Jarvis WhatsApp Message"


def _queued(minutes_old: int, key: str = "") -> str:
	name = (
		frappe.get_doc(
			{
				"doctype": MESSAGE_DT,
				"idempotency_key": key + frappe.generate_hash(length=24),
				"to_number": "919999900001",
				"template": "hello",
				"language": "en",
				"status": "Queued",
			}
		)
		.insert(ignore_permissions=True)
		.name
	)
	created = add_to_date(now_datetime(), minutes=-minutes_old)
	frappe.db.set_value(MESSAGE_DT, name, "creation", created, update_modified=False)
	return name


def _status(name: str) -> str:
	return frappe.db.get_value(MESSAGE_DT, name, "status")


class TestSettleQueued(IntegrationTestCase):
	def setUp(self):
		self.addCleanup(self._cleanup)
		frappe.db.set_single_value(SETTINGS_DT, "connected", 1)

	def _cleanup(self):
		frappe.db.delete(MESSAGE_DT)
		frappe.db.set_single_value(SETTINGS_DT, "connected", 0)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the code under test commits its rows

	def _settle(self, **admin):
		with (
			patch.object(recheck.client, "send_status", **admin) as call,
			patch.object(recheck.client, "send_template") as send_again,
		):
			recheck.settle_queued()
		# The recheck only ever reads: a call to send_template would be a second message.
		send_again.assert_not_called()
		return call

	def test_a_lost_reply_is_looked_up_by_its_key_and_settles_as_sent(self):
		name = _queued(minutes_old=5)
		key = frappe.db.get_value(MESSAGE_DT, name, "idempotency_key")
		call = self._settle(return_value={"state": "Sent", "wamid": "wamid.LATE"})
		call.assert_called_once_with(idempotency_key=key)
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, name, ["status", "wamid"]), ("Sent", "wamid.LATE"))

	def test_a_send_admin_never_received_is_failed_and_never_sent(self):
		name = _queued(minutes_old=5)
		self._settle(
			return_value={
				"state": "Failed",
				"error_code": "NeverReceived",
				"error_message": "nothing was sent",
			}
		)
		self.assertEqual(
			frappe.db.get_value(MESSAGE_DT, name, ["status", "error_code"]), ("Failed", "NeverReceived")
		)

	def test_a_young_row_may_still_be_in_flight_and_is_left_alone(self):
		name = _queued(minutes_old=1)
		self._settle().assert_not_called()
		self.assertEqual(_status(name), "Queued")

	def test_a_row_still_unsure_after_ten_minutes_becomes_unconfirmed(self):
		name = _queued(minutes_old=12)
		self._settle(return_value={"state": "Pending"})
		self.assertEqual(_status(name), "Unconfirmed")

	def _lost_answer(self, minutes_old: int, key: str = reply.JOB_KEYS[0]) -> str:
		"""An answer whose job never started: the job would have stamped ``modified``."""
		name = _queued(minutes_old, key)
		created = frappe.db.get_value(MESSAGE_DT, name, "creation")
		frappe.db.set_value(MESSAGE_DT, name, "modified", created, update_modified=False)
		return name

	def test_an_answer_whose_job_was_lost_is_settled_and_told_after_ten_minutes(self):
		young, old = self._lost_answer(8), self._lost_answer(12)
		with patch.object(recheck.assistant_reply, "report_later") as told:
			call = self._settle(return_value={"state": "Pending"})
		call.assert_called_once()  # asking about the young one would close its key
		self.assertEqual((_status(young), _status(old)), ("Queued", "Unconfirmed"))
		told.assert_called_once_with(old)

	def test_answers_that_wait_for_their_job_do_not_keep_others_from_the_recheck(self):
		for key in (*reply.JOB_KEYS, *reply.JOB_KEYS):  # answers and notices
			self._lost_answer(8, key)
		name = _queued(minutes_old=5)
		with patch.object(recheck, "_BATCH", 2):
			self._settle(return_value={"state": "Sent", "wamid": "wamid.LATE"})
		self.assertEqual(_status(name), "Sent")

	def test_no_answer_leaves_the_row_queued(self):
		# AdminValidationError is also what an admin without send_status answers.
		name = _queued(minutes_old=5)
		for answer in (
			{"side_effect": AdminUnreachableError("down")},
			{"side_effect": AdminRateLimitedError("slow")},
			{"side_effect": AdminAuthError("no")},
			{"side_effect": AdminValidationError("no such method")},
			{"return_value": {"state": "Pending"}},
			{"return_value": {"state": "Sent"}},  # no wamid: nothing to settle with
		):
			self._settle(**answer)
			self.assertEqual(_status(name), "Queued", answer)

	def test_one_row_that_fails_does_not_stop_the_others_or_the_age_limit(self):
		first, second = _queued(minutes_old=6), _queued(minutes_old=5)
		old = _queued(minutes_old=12)
		# Oldest first: the 12-minute row is asked first and is still unsure.
		replies = [
			{"state": "Pending"},
			{"state": "Sent", "wamid": "wamid.A"},
			{"state": "Sent", "wamid": "wamid.B"},
		]
		with patch.object(recheck.sync, "apply_orphan", side_effect=[RuntimeError("bug"), None]):
			self._settle(side_effect=replies)
		self.assertEqual(_status(first), "Sent")  # committed before the failing step
		self.assertEqual(_status(second), "Sent")
		self.assertEqual(_status(old), "Unconfirmed")
		self.assertTrue(frappe.db.exists("Error Log", {"reference_name": first}))

	def test_a_site_that_is_not_connected_asks_admin_nothing_but_still_ages_rows(self):
		frappe.db.set_single_value(SETTINGS_DT, "connected", 0)
		name = _queued(minutes_old=12)
		self._settle().assert_not_called()
		self.assertEqual(_status(name), "Unconfirmed")


class TestStatusCron(IntegrationTestCase):
	FIELDS = ("connected", "connect_pending_since", "status_checked_at", "last_error")

	def setUp(self):
		self.addCleanup(self._reset)
		self._reset()

	def _reset(self):
		frappe.db.set_single_value(SETTINGS_DT, dict.fromkeys(self.FIELDS))
		frappe.db.set_single_value(SETTINGS_DT, "connected", 0)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the code under test commits its rows

	def _run(self, accounts=None, error=None):
		with (
			patch.object(
				sync.client, "get_status", side_effect=error, return_value={"accounts": accounts or []}
			) as call,
			patch.object(sync.install, "ensure_opt_in_field"),
		):
			sync.refresh_status_if_due()
		return call

	def _settings(self):
		return frappe.db.get_singles_dict(SETTINGS_DT)

	def test_a_site_that_never_started_a_connect_asks_admin_nothing(self):
		self._run().assert_not_called()

	def test_a_number_that_turns_active_after_the_pane_closed_is_picked_up(self):
		frappe.db.set_single_value(SETTINGS_DT, "connect_pending_since", now_datetime())
		self._run(accounts=[{"status": "Active"}]).assert_called_once()
		row = self._settings()
		self.assertEqual((int(row.connected), row.connect_pending_since), (1, None))

	def test_a_long_sync_with_a_warning_is_watched_until_it_is_active(self):
		started = add_to_date(now_datetime(), hours=-24, minutes=-5)
		frappe.db.set_single_value(SETTINGS_DT, "connect_pending_since", started)
		self._run(accounts=[{"status": "Sync Pending", "last_error": "Keep the phone on."}])
		row = self._settings()
		self.assertEqual((int(row.connected), bool(row.connect_pending_since)), (0, True))
		self._run(accounts=[{"status": "Active"}]).assert_called_once()
		self.assertEqual(int(self._settings().connected), 1)

	def test_a_number_meta_disconnected_turns_connected_off(self):
		old = add_to_date(now_datetime(), minutes=-(sync.STATUS_EVERY_MIN + 1))
		frappe.db.set_single_value(SETTINGS_DT, {"connected": 1, "status_checked_at": old})
		self._run(accounts=[{"status": "Disconnected"}]).assert_called_once()
		self.assertEqual(int(self._settings().connected), 0)

	def test_a_connected_site_is_checked_only_once_an_hour(self):
		frappe.db.set_single_value(SETTINGS_DT, {"connected": 1, "status_checked_at": now_datetime()})
		self._run().assert_not_called()

	def test_a_connect_left_pending_for_a_day_stops_being_watched(self):
		old = add_to_date(now_datetime(), hours=-(sync.PENDING_FOR_H + 1))
		frappe.db.set_single_value(SETTINGS_DT, "connect_pending_since", old)
		self._run().assert_not_called()
		self.assertIsNone(self._settings().connect_pending_since)

	def test_an_admin_failure_is_noted_and_does_not_raise(self):
		frappe.db.set_single_value(SETTINGS_DT, "connect_pending_since", now_datetime())
		self._run(error=AdminUnreachableError("down"))
		self.assertIn("down", self._settings().last_error)

	def test_connect_starts_the_watch(self):
		frappe.set_user("Administrator")
		with patch.object(api.client, "create_ticket", return_value={"url": "https://x"}):
			api.connect()
		self.assertTrue(self._settings().connect_pending_since)


class TestAdminErrorsInThePane(IntegrationTestCase):
	"""A refusal admin explains (rate limit, unpaid plan) reaches the pane as text, not a bare 500."""

	def test_a_rate_limit_or_an_auth_refusal_is_a_plain_message(self):
		frappe.set_user("Administrator")
		for error in (AdminRateLimitedError("rate_limited"), AdminAuthError("forbidden", status_code=403)):
			with (
				patch.object(api.sync, "refresh_status", side_effect=error),
				self.assertRaises(frappe.ValidationError),
			):
				api.get_status()
