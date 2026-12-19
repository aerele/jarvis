"""The Payment Calendar chat hand-off uses a code switch."""

from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from jarvis.chat import turn_handler


class TestPaymentCalendarHandoffSwitch(TestCase):
	def test_handoff_on_without_settings_field(self):
		with patch.object(turn_handler, "frappe") as framework:
			framework.get_meta.return_value.has_field.return_value = False
			self.assertTrue(turn_handler.payment_calendar_handoff_enabled())
		framework.get_meta.assert_not_called()
		framework.db.get_single_value.assert_not_called()

	def test_handoff_on_when_setting_is_zero(self):
		settings = Mock()
		settings.get.return_value = 0
		with patch.object(turn_handler, "frappe") as framework:
			framework.get_meta.return_value.has_field.return_value = True
			framework.db.get_single_value.return_value = 0
			framework.utils.cint.side_effect = frappe.utils.cint
			self.assertTrue(turn_handler.payment_calendar_handoff_enabled(settings=settings))
			self.assertTrue(turn_handler.payment_calendar_handoff_enabled())
		settings.get.assert_not_called()
		framework.get_meta.assert_not_called()
		framework.db.get_single_value.assert_not_called()
