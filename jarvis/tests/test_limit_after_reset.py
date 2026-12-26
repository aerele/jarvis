"""An All-time token cap counts from ``Jarvis User Settings.total_tokens_at_reset``.

``total_tokens`` is the lifetime record and is never lowered by a reset, so the reset
notes where the total stood and the cap counts from there."""

from __future__ import annotations

from unittest.mock import patch

import frappe

from jarvis.chat import policy, usage
from jarvis.tests.test_user_limit_period import _row, _set_cap, _stamp, _turn
from jarvis.tests.test_user_settings import USER_A, _make_session, _UsageTestBase


class TestAllTimeCapAfterReset(_UsageTestBase):
	def _can_send(self) -> bool:
		return policy.validate_can_send(USER_A)[0]

	def test_counts_from_the_mark(self):
		_set_cap(100)
		_stamp(total_tokens=500)
		self.assertFalse(self._can_send())
		_stamp(total_tokens_at_reset=500)
		self.assertTrue(self._can_send())
		_stamp(total_tokens=599)
		self.assertTrue(self._can_send())
		_stamp(total_tokens=600)
		self.assertFalse(self._can_send())

	def test_recording_a_turn_leaves_the_mark(self):
		_set_cap(100)
		_stamp(total_tokens=500, total_tokens_at_reset=500)
		_make_session("agent:after-reset", USER_A)
		_turn("agent:after-reset", 60, 40)
		s = _row("total_tokens", "total_tokens_at_reset")
		self.assertEqual((s.total_tokens, s.total_tokens_at_reset), (600, 500))
		self.assertFalse(self._can_send())

	def test_other_periods_ignore_the_mark(self):
		_set_cap(100, "Daily")
		_stamp(period_tokens=100, total_tokens=500, total_tokens_at_reset=500)
		self.assertFalse(self._can_send())

	def test_before_migrate_the_cap_counts_the_whole_total(self):
		"""Every site that upgrades has the period columns but not this one yet."""
		_set_cap(100)
		_stamp(total_tokens=500, total_tokens_at_reset=500)
		real = frappe.db.has_column
		with patch.object(
			frappe.db, "has_column", side_effect=lambda dt, col: col != usage.RESET_FIELD and real(dt, col)
		):
			self.assertEqual(usage.period_select_fields(), list(usage.PERIOD_FIELDS))
			self.assertFalse(self._can_send())

	def test_never_negative(self):
		self.assertEqual(usage.all_time_tokens_counted(5, 9), 0)
		self.assertEqual(usage.all_time_tokens_counted(None, None), 0)
