# PLAN-QUESTION: Can B3 pass the Frappe major to hide_symbol to distinguish "1" on v15 and v16?
# X5 uses an optional frappe_major argument. The one-argument form uses v16 rules.
# PLAN-QUESTION: Should the display block keep a decimal mark for whole-number formats, as F05 does?
# The parser uses Frappe's empty mark. The block uses a mark distinct from the group mark so
# compact values and a precision override can display fractions without changing their meaning.

from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from jarvis.payment_calendar.open_index import voucher_build
from jarvis.payment_calendar.v2 import format_rules, formats
from jarvis.tests.pcal_v2_majors import major_only


class NumberFormatRulesCase(TestCase):
	def test_each_frappe_format_matches_frappe(self):
		try:
			from frappe.utils.number_format import NUMBER_FORMAT_MAP, NumberFormat
		except ImportError:
			from frappe.utils.data import get_number_format_info, number_format_info

			formats = number_format_info
		else:
			formats = NUMBER_FORMAT_MAP

			def get_number_format_info(fmt):
				parsed = NumberFormat.from_string(fmt)
				return parsed.decimal_separator, parsed.thousands_separator, parsed.precision

		for fmt in formats:
			with self.subTest(fmt=fmt):
				decimal_mark, group_mark, precision = get_number_format_info(fmt)
				group_sizes = [3, 2] if fmt == "#,##,###.##" else [3]
				self.assertEqual(
					format_rules.parse_number_format(fmt), (decimal_mark, group_mark, group_sizes, precision)
				)

	def test_apostrophe_groups(self):
		self.assertEqual(
			format_rules.number_format_block("CHF", "#'###.##", symbol_on_right=True),
			{
				"currency": "CHF",
				"symbol": "CHF",
				"symbol_on_right": True,
				"show_symbol": True,
				"number_format": "#'###.##",
				"decimal_mark": ".",
				"group_mark": "'",
				"group_sizes": [3],
				"decimals": 2,
				"compact": "international",
			},
		)

	def test_zero_decimals(self):
		self.assertEqual(format_rules.parse_number_format("#,###"), ("", ",", [3], 0))
		whole = format_rules.number_format_block("JPY", "#,###", symbol="¥")
		self.assertEqual((whole["decimal_mark"], whole["group_mark"], whole["decimals"]), (".", ",", 0))
		with_fractions = format_rules.number_format_block("EUR", "#.###", currency_precision="2")
		self.assertEqual(
			(with_fractions["decimal_mark"], with_fractions["group_mark"], with_fractions["decimals"]),
			(",", ".", 2),
		)
		for precision in (0, "0"):
			with self.subTest(precision=precision):
				block = format_rules.number_format_block("KWD", "#,###.###", currency_precision=precision)
				self.assertEqual(block["decimals"], 0)
		self.assertEqual(format_rules.number_format_block("USD")["number_format"], "#,###.##")

	@major_only("15", pair="test_v16_currency_precision_zero_consistent")
	def test_v15_currency_precision_zero_consistent(self):
		self._assert_currency_precision_zero(3)

	@major_only("16", pair="test_v15_currency_precision_zero_consistent")
	def test_v16_currency_precision_zero_consistent(self):
		self._assert_currency_precision_zero(0)

	def _assert_currency_precision_zero(self, expected):
		db = Mock()
		db.get_default.return_value = "0"
		db.get_value.return_value = {"number_format": "#,###.###"}
		with (
			patch.object(frappe, "db", db),
			patch.object(frappe, "get_system_settings", return_value=1),
			patch.object(frappe.defaults, "get_global_default", return_value=None),
			patch.object(
				voucher_build, "_configured_precision", wraps=voucher_build._configured_precision
			) as configured,
		):
			self.assertEqual(formats.currency_block("KWD")["decimals"], expected)
		configured.assert_called_once_with()

	def test_indian_compact_only(self):
		for currency in ("USD", "INR"):
			with self.subTest(currency=currency):
				indian = format_rules.number_format_block(currency, "#,##,###.##")
				international = format_rules.number_format_block(currency, "#,###.##")
				self.assertEqual((indian["compact"], indian["group_sizes"]), ("indian", [3, 2]))
				self.assertEqual(
					(international["compact"], international["group_sizes"]), ("international", [3])
				)

	def test_intl_chain_no_repeat(self):
		for code, expected in (
			("zh-TW", ["zh-TW", "zh", "en"]),
			("sr_Latn_RS", ["sr_Latn_RS", "sr", "en"]),
			("en-GB", ["en-GB", "en"]),
			("de", ["de", "en"]),
			("en", ["en"]),
		):
			with self.subTest(code=code):
				self.assertEqual(format_rules.intl_chain(code), expected)

	def test_hide_symbol_values_both_majors(self):
		for major, value, expected in (
			(15, "Yes", True),
			(15, "1", False),
			(16, "Yes", True),
			(16, "1", True),
			(16, 1, False),
			(16, "No", False),
			(16, "0", False),
			(16, None, False),
		):
			with self.subTest(major=major, value=value):
				hidden = format_rules.hide_symbol(value, frappe_major=major)
				self.assertIs(hidden, expected)
				block = format_rules.number_format_block("USD", symbol="$", show_symbol=not hidden)
				self.assertIs(block["show_symbol"], not expected)
				self.assertEqual(block["symbol"], "$")
