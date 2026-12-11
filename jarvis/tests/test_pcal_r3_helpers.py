"""Unit tests for the shared Payment Calendar database and date helpers."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from jarvis.payment_calendar import batch_permission, guard
from jarvis.payment_calendar.errors import CalendarSourceUnavailable


class OperationalError(Exception):
	pass


class InternalError(Exception):
	pass


class DriverInterfaceError(Exception):
	pass


class TestMayHaveRolledBack(TestCase):
	def setUp(self):
		driver = SimpleNamespace(
			OperationalError=OperationalError,
			InternalError=InternalError,
			is_interface_error=lambda error: isinstance(error, DriverInterfaceError),
		)
		patcher = patch.object(frappe, "db", driver)
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_frappe_transaction_errors(self):
		for error in (frappe.QueryDeadlockError("deadlock"), frappe.QueryTimeoutError("lock wait")):
			with self.subTest(error=error):
				self.assertIs(guard.may_have_rolled_back(error), True)

	def test_driver_errors_that_may_end_the_transaction(self):
		for code in (1213, 1205, 2006, 2013, 2055, 1927, 4031):
			with self.subTest(code=code):
				self.assertIs(guard.may_have_rolled_back(OperationalError(code)), True)
		self.assertIs(guard.may_have_rolled_back(InternalError(1213)), True)

	def test_driver_own_interface_check_without_interface_error_attribute(self):
		self.assertIs(guard.may_have_rolled_back(DriverInterfaceError("closed")), True)
		self.assertIs(guard.may_have_rolled_back(ValueError("closed")), False)

	def test_statement_errors_and_other_errors_leave_the_transaction_usable(self):
		for error in (
			OperationalError(1054, "unknown column"),
			OperationalError(1969, "statement timeout"),
			OperationalError(),
			RuntimeError(1213),
			TimeoutError(),
			None,
		):
			with self.subTest(error=error):
				self.assertIs(guard.may_have_rolled_back(error), False)


class TestReadView(TestCase):
	def test_marker_follows_the_context(self):
		self.assertFalse(batch_permission.view_is_open())
		token = batch_permission._VIEW_OPEN.set(True)
		try:
			self.assertTrue(batch_permission.view_is_open())
		finally:
			batch_permission._VIEW_OPEN.reset(token)
		self.assertFalse(batch_permission.view_is_open())

	def test_poison_outside_a_view_does_not_roll_back(self):
		rollback = Mock()
		with patch.object(frappe, "db", SimpleNamespace(rollback=rollback)):
			batch_permission._poison_view()
		rollback.assert_not_called()

	def test_poison_inside_a_view_calls_its_rollback_and_swallows_the_refusal(self):
		rollback = Mock(side_effect=CalendarSourceUnavailable("source_changed"))
		token = batch_permission._VIEW_OPEN.set(True)
		self.addCleanup(batch_permission._VIEW_OPEN.reset, token)
		with patch.object(frappe, "db", SimpleNamespace(rollback=rollback)):
			batch_permission._poison_view()
		rollback.assert_called_once_with()


class TestSiteDate(TestCase):
	def test_today_uses_the_site_date(self):
		with patch.object(frappe.utils, "nowdate", return_value="2099-01-01"):
			self.assertEqual(batch_permission.today(), "2099-01-01")

	def test_private_date_uses_the_public_date_binding(self):
		with patch.object(batch_permission, "today", return_value="2099-01-01"):
			self.assertEqual(batch_permission._today(), "2099-01-01")
