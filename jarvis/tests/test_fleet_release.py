"""A Fleet sign-in this site dropped is released on Fleet, even when Fleet is down
at the time: the failure is kept and the hourly sweep retries it."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from jarvis import admin_client
from jarvis.connectors import fleet_release
from jarvis.exceptions import AdminUnreachableError

DT = fleet_release.DT


def _due(connection: str) -> None:
	frappe.db.set_value(DT, connection, "next_retry_at", add_to_date(now_datetime(), minutes=-1))


class TestFleetRelease(FrappeTestCase):
	def setUp(self):
		frappe.db.delete(DT)

	def _release(self, connection: str, error: Exception | None = None):
		with patch.object(admin_client, "oauth_gateway_disconnect", side_effect=error) as call:
			released = fleet_release.release(connection)
		return released, call

	def test_a_release_fleet_did_not_take_is_kept_and_retried_until_it_is(self):
		down = AdminUnreachableError("admin is unreachable")
		self.assertEqual(self._release("conn-1", down)[0], False)
		self._release("conn-1", down)  # a second failure updates the same row
		row = frappe.get_doc(DT, "conn-1")
		self.assertEqual((row.attempts, row.last_error), (2, "admin is unreachable"))
		self.assertGreater(row.next_retry_at, now_datetime())

		_due("conn-1")
		with patch.object(admin_client, "oauth_gateway_disconnect") as call:
			fleet_release.retry_due()
		call.assert_called_once_with(connection="conn-1")
		self.assertFalse(frappe.db.exists(DT, "conn-1"))

	def test_the_sweep_waits_for_the_retry_time_and_stops_while_fleet_is_down(self):
		down = AdminUnreachableError("admin is unreachable")
		for connection in ("conn-a", "conn-b", "conn-later"):
			self._release(connection, down)
		_due("conn-a")
		_due("conn-b")
		with patch.object(admin_client, "oauth_gateway_disconnect", side_effect=down) as call:
			fleet_release.retry_due()
		self.assertEqual(call.call_count, 1)  # Fleet is down: the rest would fail the same way
		with patch.object(admin_client, "oauth_gateway_disconnect") as call:
			fleet_release.retry_due()
		self.assertEqual([c.kwargs["connection"] for c in call.call_args_list], ["conn-b"])
		self.assertEqual(sorted(frappe.get_all(DT, pluck="name")), ["conn-a", "conn-later"])

	def test_a_release_that_never_succeeds_is_given_up_with_one_error_log(self):
		down = AdminUnreachableError("admin is unreachable")
		self._release("conn-old", down)
		frappe.db.set_value(
			DT,
			"conn-old",
			"creation",
			add_to_date(now_datetime(), days=-fleet_release.GIVE_UP_AFTER_DAYS - 1),
		)
		with patch.object(frappe, "log_error") as log:
			self._release("conn-old", down)
		log.assert_called_once()
		self.assertFalse(frappe.db.exists(DT, "conn-old"))

	def test_an_empty_connection_name_is_never_sent_or_kept(self):
		released, call = self._release("")
		call.assert_not_called()
		self.assertFalse(released)
		self.assertFalse(frappe.get_all(DT))
