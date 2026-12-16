"""Check the batch event writer and fixture retries."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import NonCallableMock, call, patch

import frappe

from jarvis.payment_calendar import batch_permission, permissions, read_log
from jarvis.tests import batch_permission_fixtures
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.batch_permission_fixtures import (
	BatchCase,
)
from jarvis.tools._preview_sandbox import preview_sandbox


class TestCalendarPermissionFallbacks(TestCase):
	def test_batch_preserves_the_query_result_for_administrator(self):
		with (
			patch_local("session", SimpleNamespace(user="Administrator")),
			patch.object(batch_permission, "_live_gate", return_value=None),
			patch.object(batch_permission, "batch_plan") as plan,
		):
			names = {"INV-001", "INV-002"}
			self.assertEqual(batch_permission.batch_visible("Sales Invoice", names, "read"), names)
		plan.assert_not_called()

	def test_query_permission_error_discards_partial_visibility(self):
		names = {f"INV-{number:03d}" for number in range(501)}
		with patch.object(frappe, "get_list", side_effect=[["INV-000"], frappe.PermissionError]) as query:
			self.assertEqual(permissions.visible_names("Sales Invoice", names), set())
		self.assertEqual(query.call_count, 2)

	def test_fallback_still_returns_visible_names_if_the_counter_is_unavailable(self):
		with (
			patch_local(batch_permission.FREEZE, None),
			patch_local(batch_permission.STATS, []),
			patch.object(batch_permission, "_live_gate", return_value="breaker"),
			patch.object(batch_permission, "_today", return_value="2026-03-01"),
			patch.object(batch_permission, "_per_doc", return_value={"INV-001"}),
			patch.object(read_log, "site_count", side_effect=[ConnectionError, TimeoutError]) as count,
		):
			names = {"INV-001", "INV-002"}
			self.assertEqual(batch_permission.batch_visible("Sales Invoice", names, "read"), {"INV-001"})
			with self.assertRaises(TimeoutError):
				batch_permission.batch_visible("Sales Invoice", names, "read")
		self.assertEqual(count.call_args_list, [call("permission_batch:breaker", "2026-03-01")] * 2)


class TestRequestEventDeduplication(TestCase):
	def test_distinct_messages_have_separate_error_log_windows(self):
		keys = set()

		def claim(command, key, value, mode, expiry, window):
			self.assertEqual((command, value, mode, expiry), ("SET", "1", "NX", "EX"))
			self.assertEqual(window, batch_permission.PERSISTENT_EVENT_WINDOW_S)
			if key in keys:
				return False
			keys.add(key)
			return True

		cache = SimpleNamespace(make_key=lambda key: key, execute_command=claim)
		operation = batch_permission.EVENT_PLAN
		title = f"{batch_permission.EVENT_TITLE} {operation}"
		with (
			patch_local(batch_permission.EVENTS, []),
			patch_local(batch_permission.QUIET, False),
			patch.object(frappe, "cache", cache),
			patch.object(frappe, "log_error") as log_error,
		):
			for message in ("first plan change", "first plan change", "second plan change"):
				batch_permission.queue_event(operation, message)
		self.assertEqual(
			log_error.call_args_list,
			[call(title=title, message=message) for message in ("first plan change", "second plan change")],
		)
		self.assertEqual(len(keys), 2)


class TestNoTestLeavesAnErrorLogRow(BatchCase):
	def test_an_event_outside_a_view_reaches_a_patched_writer_not_the_error_log(self):
		self.assertIsInstance(read_log.error_log_once, NonCallableMock)
		rows = frappe.db.count("Error Log", {"method": ("like", "Payment Calendar batch permission%")})
		batch_permission.queue_event(batch_permission.EVENT_PLAN, "permission plan runs per document: test")
		self.error_log_once.assert_called_once()
		self.assertEqual(
			frappe.db.count("Error Log", {"method": ("like", "Payment Calendar batch permission%")}), rows
		)


class TestAnEventAfterAPreviewSandbox(BatchCase):
	"""A preview sandbox leaves `commit` and `rollback` on `frappe.db`; that is not an open snapshot view."""

	def test_an_event_outside_a_view_is_written_at_once_and_no_rollback_is_sent(self):
		left = set(vars(frappe.db))
		self.addCleanup(lambda: [vars(frappe.db).pop(name, None) for name in set(vars(frappe.db)) - left])
		with preview_sandbox():
			pass
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			batch_permission.queue_event(
				batch_permission.EVENT_PLAN, "permission plan runs per document: test"
			)
			routing_statements = [c.args[0].strip().lower() for c in sql.call_args_list if c.args]
		self.error_log_once.assert_called_once()
		self.assertEqual([s for s in routing_statements if s.startswith("rollback")], [])


class TestFixtureBuildRetry(TestCase):
	def test_a_busy_site_ends_the_build_after_a_few_short_waits_and_the_error_is_raised(self):
		with (
			patch.object(
				batch_permission_fixtures, "BatchFixtures", side_effect=frappe.QueryDeadlockError
			) as build,
			patch.object(batch_permission_fixtures.time, "sleep") as sleep,
			patch.object(frappe.db, "rollback"),
			patch.object(frappe.db, "savepoint"),
		):
			with self.assertRaises(frappe.QueryDeadlockError):
				batch_permission_fixtures.build_fixtures()
		self.assertEqual(build.call_count, 4)
		self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), 15)
		self.assertEqual(sleep.call_count, 3, "no wait after the last attempt")
