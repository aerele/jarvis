# PLAN-QUESTION: Does D-1's "only money rounds" apply to sums and differences?
# These tests use q for explicit rounding and keep nadd and nsub exact.
from decimal import Decimal
from unittest import TestCase

from jarvis.payment_calendar.v2.money import dec, money, nadd, nsub, q


class TestMoney(TestCase):
	def test_float_refused(self):
		with self.assertRaises(TypeError):
			dec(1.25)
		for value in ("1.25", Decimal("1.25"), 2):
			with self.subTest(value=value):
				result = dec(value)
				self.assertIsInstance(result, Decimal)
				self.assertEqual(result, Decimal(value))

	def test_half_up_negative(self):
		self.assertEqual(q("-1.225", 2), Decimal("-1.23"))
		self.assertEqual(q("1.225", 2), Decimal("1.23"))

	def test_p0_and_p3(self):
		self.assertEqual(money("1.5", 0), "2")
		self.assertEqual(money("1.2345", 3), "1.235")
		self.assertEqual(money(1, 3), "1.000")
		self.assertEqual(money("1E+3", 3), "1000.000")

	def test_no_exponent_zero(self):
		self.assertEqual(money("0E-9", 2), "0.00")
		self.assertEqual(money(Decimal("0E-9"), 9), "0.000000000")

	def test_none_propagates(self):
		self.assertIsNone(money(None, 2))
		self.assertIsNone(nadd("1", None, "2"))
		self.assertIsNone(nsub(None, "2"))
		self.assertIsNone(nsub("1", None))
		self.assertEqual(nadd(), Decimal(0))
		self.assertEqual(nsub("1.004", 1), Decimal("0.004"))

	def test_minus_zero(self):
		self.assertEqual(money("-0.00", 2), "0.00")
		self.assertEqual(money("-0.004", 2), "0.00")
		self.assertEqual(money("-0.4", 0), "0")

	def test_nadd_never_rounds(self):
		total = nadd("0.004", Decimal("0.004"), 0)
		self.assertEqual(total, Decimal("0.008"))
		self.assertEqual(money(total, 2), "0.01")

		large = "123456789012345678901234.000000001"
		step = "0.000000001"
		large_total = nadd(large, step)
		self.assertEqual(large_total, Decimal("123456789012345678901234.000000002"))
		self.assertEqual(money(large_total, 9), "123456789012345678901234.000000002")
		self.assertEqual(nsub(large_total, large), Decimal(step))
