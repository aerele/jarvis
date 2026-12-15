"""The crons that keep the tenant true to admin when nobody has the pane open."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from jarvis.exceptions import AdminAuthError, AdminContractError, AdminRateLimitedError, AdminUnreachableError
from jarvis.whatsapp import api, recheck, sync

SETTINGS_DT = "Jarvis WhatsApp Settings"
MESSAGE_DT = "Jarvis WhatsApp Message"
_COMPONENTS = json.dumps([{"type": "body", "parameters": [{"type": "text", "text": "Acme"}]}])


def _queued(minutes_old: int, components: str | None = _COMPONENTS) -> str:
	name = (
		frappe.get_doc(
			{
				"doctype": MESSAGE_DT,
				"idempotency_key": frappe.generate_hash(length=24),
				"to_number": "919999900001",
				"template": "hello",
				"language": "en",
				"status": "Queued",
				"request_components": components,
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
		with patch.object(recheck.client, "send_template", **admin) as call:
			recheck.settle_queued()
		return call

	def test_a_lost_reply_is_asked_again_with_the_same_key_and_settles_as_sent(self):
		name = _queued(minutes_old=5)
		key = frappe.db.get_value(MESSAGE_DT, name, "idempotency_key")
		call = self._settle(return_value={"wamid": "wamid.LATE", "duplicate": True})
		self.assertEqual(call.call_args.kwargs["idempotency_key"], key)
		self.assertEqual(call.call_args.kwargs["components"], _COMPONENTS)
		self.assertEqual(frappe.db.get_value(MESSAGE_DT, name, ["status", "wamid"]), ("Sent", "wamid.LATE"))

	def test_a_young_row_may_still_be_in_flight_and_is_left_alone(self):
		name = _queued(minutes_old=1)
		self._settle().assert_not_called()
		self.assertEqual(_status(name), "Queued")

	def test_a_row_still_unsure_after_ten_minutes_becomes_unconfirmed(self):
		still_unknown = _queued(minutes_old=12)
		with_pdf = _queued(minutes_old=12, components=None)  # a PDF send is never repeated
		self._settle(side_effect=AdminContractError("unknown", code="OutcomeUnknown"))
		self.assertEqual(_status(still_unknown), "Unconfirmed")
		self.assertEqual(_status(with_pdf), "Unconfirmed")

	def test_a_pdf_send_is_never_asked_again(self):
		name = _queued(minutes_old=5, components=None)
		self._settle().assert_not_called()
		self.assertEqual(_status(name), "Queued")

	def test_a_refusal_that_says_nothing_about_the_first_attempt_leaves_the_row_queued(self):
		# Admin checks the account and the request before it looks up the key, so NoAccount
		# (a disconnect after the first attempt went out) proves nothing.
		name = _queued(minutes_old=5)
		for error in (
			AdminUnreachableError("down"),
			AdminRateLimitedError("slow"),
			AdminAuthError("no"),
			AdminContractError("no number", code="NoAccount"),
			AdminContractError("other message", code="KeyReused"),
			AdminContractError("in flight", code="SendInFlight"),
		):
			self._settle(side_effect=error)
			self.assertEqual(_status(name), "Queued")

	def test_a_refusal_from_meta_marks_the_row_failed(self):
		name = _queued(minutes_old=5)
		self._settle(side_effect=AdminContractError("Template gone.", code="TemplateMissing"))
		self.assertEqual(
			frappe.db.get_value(MESSAGE_DT, name, ["status", "error_code"]), ("Failed", "TemplateMissing")
		)

	def test_one_row_that_fails_does_not_stop_the_others_or_the_age_limit(self):
		first, second = _queued(minutes_old=6), _queued(minutes_old=5)
		old_pdf = _queued(minutes_old=12, components=None)
		replies = [{"wamid": "wamid.A"}, {"wamid": "wamid.B"}]
		with patch.object(recheck.sync, "apply_orphan", side_effect=[RuntimeError("bug"), None]):
			self._settle(side_effect=replies)
		self.assertEqual(_status(first), "Sent")  # committed before the failing step
		self.assertEqual(_status(second), "Sent")
		self.assertEqual(_status(old_pdf), "Unconfirmed")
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
