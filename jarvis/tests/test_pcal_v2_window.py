"""Pure tests for the Payment Calendar v2 due-date window (R1a-AC10)."""

from unittest import TestCase

from jarvis.payment_calendar.open_index.window import choose_window, is_outlier


class TestPaymentCalendarWindow(TestCase):
	def test_all_inside_120(self) -> None:
		"""Use the exact minimum and maximum when all terms fit."""
		self.assertEqual(choose_window({40: 3, 12: 2}), (12, 40))
		self.assertEqual(choose_window({130: 3, 10: 2}), (10, 130))

	def test_negative_lag(self) -> None:
		"""Keep the sign of the lower limit and include both limits."""
		lmin, lmax = choose_window({200: 1, -30: 4, 25: 2})
		self.assertEqual((lmin, lmax), (-30, 25))
		self.assertFalse(is_outlier(-30, lmin, lmax))
		self.assertFalse(is_outlier(25, lmin, lmax))
		self.assertTrue(is_outlier(-31, lmin, lmax))
		self.assertTrue(is_outlier(26, lmin, lmax))

	def test_wide_tail_becomes_outliers(self) -> None:
		"""Maximize term count and exclude lags 121 days apart."""
		lag_counts = {121: 2, 0: 10, -1: 2, 120: 6, 122: 1, 123: 1, -121: 1}
		lmin, lmax = choose_window(lag_counts)
		self.assertEqual((lmin, lmax), (0, 120))
		self.assertEqual(
			{lag for lag in lag_counts if is_outlier(lag, lmin, lmax)},
			{-121, -1, 121, 122, 123},
		)

	def test_tie_rule(self) -> None:
		"""Choose the lower limit closest to zero, then the smallest upper limit."""
		self.assertEqual(choose_window({-200: 5, -30: 5}), (-30, -30))
		self.assertEqual(choose_window({160: 5, -40: 5}), (-40, -40))
		self.assertEqual(choose_window({200: 3, 25: 3, 60: 1, 201: 1}), (0, 60))

	def test_empty_raises(self) -> None:
		"""Leave the window unset when the histogram is empty."""
		with self.assertRaises(ValueError):
			choose_window({})

	def test_10_year_term_is_outlier(self) -> None:
		"""Send a distant term to the outlier path."""
		ten_year_lag = 3653
		lmin, lmax = choose_window({ten_year_lag: 1, 0: 3, 45: 2})
		self.assertEqual((lmin, lmax), (0, 45))
		self.assertTrue(is_outlier(ten_year_lag, lmin, lmax))
