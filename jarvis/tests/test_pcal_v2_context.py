# PLAN-QUESTION: F02 gives nav two null bounds. Use that shape for OP-4.
# PLAN-QUESTION: Gate.voucher_doctypes covers the whole build. Check the non-invoice
# types for both open sides, since the gate does not give their side.
# PLAN-QUESTION: R1a forbids a select-only invoice side. Keep its context masks
# empty, and check the dropped schedule fields through the mask gate.
"""R1b-AC12 checks for Payment Calendar v2 context and formats."""

from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock, call, patch
from uuid import uuid4

import frappe
from freezegun import freeze_time
from pymysql.err import OperationalError, ProgrammingError

from jarvis.payment_calendar import api_v2, pcal_gate
from jarvis.payment_calendar.open_index import state, voucher_build
from jarvis.payment_calendar.v2 import constants, formats, payload
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_api_case import V2ApiCase
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_majors import current_major, major_only
from jarvis.tests.pcal_v2_mask_fixtures import MaskFixtures
from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time

SI = "Sales Invoice"
PI = "Purchase Invoice"
PS = "Payment Schedule"
FORBIDDEN_SIDE = {"status": "forbidden", "masked": [], "hidden": {}}
CONTEXT_UTC = datetime(2026, 12, 4, 19, tzinfo=timezone.utc)
CONTEXT_DAY = datetime(2026, 12, 5)
CURRENCIES = {
	"INR": ("₹", 0, "#,##,###.##", ".", ",", [3, 2], 2),
	"USD": ("$", 0, "#,###.##", ".", ",", [3], 2),
	"EUR": ("€", 1, "#.###,##", ",", ".", [3], 2),
	"CHF": ("", 0, "#'###.##", ".", "'", [3], 2),
	"JPY": ("¥", 0, "#,###", ".", ",", [3], 0),
	"KWD": ("KD", 0, "#,###.###", ".", ",", [3], 3),
}


class TestContext(V2ApiCase, TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = "_JPC2_" + uuid4().hex[:10]

	def setUp(self):
		super().setUp()
		formats.clear()
		self.addCleanup(formats.clear)
		self.settings = {
			"currency_precision": "",
			"date_format": "dd-mm-yyyy",
			"number_format": "#,###.##",
			"time_format": "HH:mm:ss",
			"time_zone": "Asia/Kolkata",
			"use_number_format_from_currency": 1,
		}
		self.user_defaults = {}
		self.currency = "INR"
		self.currencies = CURRENCIES.copy()
		self.hidden_symbol_setting = None
		self.enterContext(patch_local("lang", "en"))
		self.enterContext(patch.object(api_v2, "refresh_actor_access"))
		self.enterContext(patch.object(frappe, "get_system_settings", side_effect=self.settings.get))
		self.enterContext(
			patch.object(frappe.defaults, "get_global_default", side_effect=self._global_default)
		)
		self.enterContext(
			patch.object(frappe.defaults, "get_user_default", side_effect=self.user_defaults.get)
		)
		self.db = self.enterContext(patch.object(frappe.local, "db", Mock()))
		self.db.OperationalError = OperationalError
		self.db.ProgrammingError = ProgrammingError
		self.db.get_default.side_effect = self.settings.get
		self.db.get_single_value.side_effect = lambda doctype, field, **kw: self.settings.get(field)
		self.db.get_value.side_effect = self._get_value
		self.db.is_table_missing.return_value = False
		self.db.is_statement_timeout.return_value = False
		# ERPNext v15 caches its open precision by site. These tests vary share precision.
		self.enterContext(patch("erpnext.accounts.utils.get_currency_precision", return_value=2))
		self.gate = self.enterContext(patch.object(pcal_gate, "entry", return_value=self._gate()))
		self.masks = self.enterContext(patch.object(pcal_gate, "masked_fields", return_value=[]))
		self.can_export = self.enterContext(patch.object(frappe.permissions, "can_export", return_value=True))
		if current_major() == "16":
			self.enterContext(patch.object(frappe.client_cache, "get_doc", return_value=self.user_defaults))

	def test_f02_shape(self):
		self.enterContext(self._utc_clock())
		self.assertEqual(
			api_v2.get_context(self.company),
			{
				"ok": True,
				"data": {
					"schema": 2,
					"company": {"name": self.company, "currency": "INR"},
					"today": "2026-12-05",
					"access": {
						side: {"status": "ok", "masked": [], "hidden": {}}
						for side in ("payable", "receivable")
					},
					"can_export": {"payable": True, "receivable": True},
					"formats": {
						"precision": 2,
						"currency": {
							"INR": self._expected_block("INR", "#,##,###.##", ".", ",", [3, 2], 2),
						},
						"date": {
							"date_format": "dd-mm-yyyy",
							"time_format": "HH:mm:ss",
							"time_zone": "Asia/Kolkata",
							"first_weekday": "Monday",
						},
						"language": {"code": "en", "intl_chain": ["en"]},
					},
					"nav": {"min_ym": None, "max_ym": None},
				},
			},
		)
		self.gate.assert_called_once_with(self.company)

	def test_get_context_uses_contract_assembler(self):
		with (
			self._utc_clock(),
			patch.object(payload, "context_payload", wraps=payload.context_payload) as assemble,
		):
			result = api_v2.get_context(self.company)
		assemble.assert_called_once()
		self.assertTrue(result["ok"])

	def test_receivable_forbidden_f03(self):
		self.enterContext(freeze_site_time(CONTEXT_DAY))
		self.gate.return_value = self._gate(receivable="forbidden")
		data = api_v2.get_context(self.company)["data"]
		self.assertEqual(data["access"]["receivable"], FORBIDDEN_SIDE)
		self.assertEqual(data["access"]["payable"], {"status": "ok", "masked": [], "hidden": {}})
		self.assertEqual(data["can_export"], {"payable": True, "receivable": False})
		self.can_export.assert_called_once_with(PI)

	def test_formats_matrix(self):
		for currency, (_, _, pattern, decimal, group, sizes, decimals) in CURRENCIES.items():
			for use_currency in (0, 1):
				for precision in ("", "0", "4"):
					with self.subTest(currency=currency, use_currency=use_currency, precision=precision):
						self.settings.update(
							use_number_format_from_currency=use_currency, currency_precision=precision
						)
						self.hidden_symbol_setting = "Yes" if currency == "USD" else None
						display = (
							(pattern, decimal, group, sizes, decimals)
							if use_currency
							else ("#,###.##", ".", ",", [3], 2)
						)
						expected = self._expected_block(currency, *display, show=currency != "USD")
						# C-3: On v15, "0" uses the selected format's precision.
						if precision and (precision != "0" or current_major() != "15"):
							expected["decimals"] = int(precision)
						self.assertEqual(formats.currency_block(currency), expected)

		self.settings.update(use_number_format_from_currency=1, currency_precision="")
		self.currencies["EUR"] = ("€", 1, "", ",", ".", [3], 2)
		self.user_defaults["number_format"] = "#.###,##"
		self.hidden_symbol_setting = "1"
		self.assertEqual(
			formats.currency_block("EUR"),
			self._expected_block("EUR", "#.###,##", ",", ".", [3], 2, show=current_major() == "15"),
		)
		self.settings.update(
			date_format="mm/dd/yyyy",
			time_format="HH:mm",
			time_zone="America/New_York",
			first_day_of_the_week="Sunday",
		)
		with patch.object(frappe.local, "lang", "zh-TW"):
			result = formats.context_formats(self.company)
		self.assertEqual(result["language"], {"code": "zh-TW", "intl_chain": ["zh-TW", "zh", "en"]})
		self.assertEqual(
			result["date"],
			{
				"date_format": "mm/dd/yyyy",
				"time_format": "HH:mm",
				"time_zone": "America/New_York",
				"first_weekday": "Sunday",
			},
		)

	def test_precision_d1_kwd_company_on_two_decimal_site(self):
		self.currency = "KWD"
		self.settings["use_number_format_from_currency"] = 0
		result = formats.context_formats(self.company)
		self.assertEqual(result["precision"], 3)
		self.assertEqual(result["currency"]["KWD"]["decimals"], 2)

	def test_share_precision_is_voucher_build_precision(self):
		self.currency = "KWD"
		with patch.object(voucher_build, "precisions", wraps=voucher_build.precisions) as precisions:
			self.assertEqual(formats.share_precision(self.company), 3)
			precisions.assert_called_once_with(self.company)
		self.assertEqual(
			formats.share_precision(self.company), int(state.precisions(self.company).split(",")[1])
		)

	def test_precision_site_level_not_user(self):
		self.settings["use_number_format_from_currency"] = 0
		for pattern, decimals in (("#,###.###", 3), ("#,###", 0)):
			with self.subTest(pattern=pattern):
				self.user_defaults["number_format"] = pattern
				result = formats.context_formats(self.company)
				self.assertEqual(result["precision"], 2)
				self.assertEqual(result["currency"]["INR"]["decimals"], decimals)
		self.settings["currency_precision"] = "0" if current_major() == "16" else "1"
		self.assertEqual(formats.share_precision(self.company), int(self.settings["currency_precision"]))

	def test_can_export_counts_index_voucher_types(self):
		self.enterContext(freeze_site_time(CONTEXT_DAY))
		self.gate.return_value = self._gate(voucher_doctypes=(SI, PI, "Journal Entry", "Journal Entry"))
		self.can_export.side_effect = lambda doctype: doctype != "Journal Entry"
		result = api_v2.get_context(self.company)
		self.assertEqual(result["data"]["can_export"], {"payable": False, "receivable": False})
		self.assertCountEqual(
			self.can_export.call_args_list, [call(PI), call(SI), call("Journal Entry"), call("Journal Entry")]
		)
		self.assertIn(
			call("Payable", voucher_doctypes=self.gate.return_value.voucher_doctypes),
			self.masks.call_args_list,
		)
		self.assertIn(
			call("Receivable", voucher_doctypes=self.gate.return_value.voucher_doctypes),
			self.masks.call_args_list,
		)

	def test_both_sides_forbidden_forbidden(self):
		self.gate.side_effect = frappe.PermissionError
		self.assertEqual(
			api_v2.get_context(self.company),
			{"ok": False, "state": "forbidden", "code": "forbidden", "retryable": False},
		)
		self.db.get_value.assert_not_called()
		self.masks.assert_not_called()
		self.can_export.assert_not_called()

	def test_settings_fingerprint_tracks_site_and_company_changes(self):
		initial = formats.settings_fp(self.company)
		for field, value in (
			("currency_precision", "0"),
			("number_format", "#.###,##"),
			("time_zone", "America/New_York"),
		):
			with patch.dict(self.settings, {field: value}):
				self.assertNotEqual(formats.settings_fp(self.company), initial)
		with patch.object(constants, "BOOK_FORMAT", "new"):
			self.assertNotEqual(formats.settings_fp(self.company), initial)
		self.currencies["INR"] = ("₹", 0, "#,###.##", ".", ",", [3], 2)
		self.assertNotEqual(formats.settings_fp(self.company), initial)
		changed_format = formats.settings_fp(self.company)
		self.currency = "USD"
		self.assertNotEqual(formats.settings_fp(self.company), changed_format)

	def _utc_clock(self):
		# Keep the UTC-to-site date boundary in F02.
		return patch(
			"frappe.utils.data.now_datetime",
			side_effect=lambda: frappe.utils.convert_utc_to_system_timezone(CONTEXT_UTC).replace(tzinfo=None),
		)

	def _gate(self, *, receivable="ok", voucher_doctypes=()):
		return pcal_gate.Gate(
			company=self.company,
			actor=frappe.session.user,
			status={"Payable": "ok", "Receivable": receivable},
			masked={},
			sales_person_rowgate=False,
			voucher_doctypes=voucher_doctypes,
		)

	def _global_default(self, name):
		return self.hidden_symbol_setting if name == "hide_currency_symbol" else self.settings.get(name)

	def _get_value(self, doctype, name, fields, **kwargs):
		if doctype == "Company":
			return self.currency
		symbol, right, pattern, *_ = self.currencies[name]
		values = frappe._dict(symbol=symbol, symbol_on_right=right, number_format=pattern)
		if isinstance(fields, str):
			return values[fields]
		return values if kwargs.get("as_dict") else tuple(values[field] for field in fields)

	def _expected_block(self, code, pattern, decimal, group, sizes, decimals, *, show=True):
		symbol, right, *_ = self.currencies[code]
		return {
			"currency": code,
			"symbol": symbol or code,
			"symbol_on_right": bool(right),
			"show_symbol": show,
			"number_format": pattern,
			"decimal_mark": decimal,
			"group_mark": group,
			"group_sizes": sizes,
			"decimals": decimals,
			"compact": "indian" if pattern == "#,##,###.##" else "international",
		}


class TestContextMasks(V2ApiCase, TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()
		cls.enterClassContext(freeze_site_time(CONTEXT_DAY))
		cls.enterClassContext(MaskFixtures.as_mask_user("Administrator"))
		frappe.db.savepoint("pcal_v2_context_company")
		cls.addClassCleanup(frappe.db.value_cache.clear)
		cls.addClassCleanup(frappe.db.rollback, save_point="pcal_v2_context_company")
		cls.fx = MaskFixtures("_JPC2_" + uuid4().hex[:10])

	def setUp(self):
		super().setUp()
		formats.clear()
		self.addCleanup(formats.clear)
		frappe.db.savepoint("pcal_v2_context_masks")
		self.addCleanup(self.fx.clear_mask_caches)
		self.addCleanup(frappe.db.value_cache.clear)
		self.addCleanup(frappe.db.rollback, save_point="pcal_v2_context_masks")

	def test_fixture_imports_resolve(self):
		self.assertIsInstance(self.fx, V2Fixtures)

	@major_only("16", pair="single:v15 has no native masks")
	def test_due_date_masked_f04(self):
		self._check_due_date_masks(native=True)

	@major_only("15", pair="single:v16 has the native mask test")
	def test_due_date_masked_f04_permlevel(self):
		self._check_due_date_masks(native=False)

	def test_select_only_user_context_masks_ps_fields(self):
		user = self.fx.select_only_user()
		with (
			self.fx.as_mask_user(user),
			patch.object(pcal_gate.permissions, "can_run_standard_report", return_value=True),
		):
			self.assertTrue(frappe.only_has_select_perm(SI))
			self.assertFalse(frappe.has_permission(SI, "read", ignore_share_permissions=True))
			fields = pcal_gate.mask_list("Receivable")
			expected = {field.fieldname for field in fields if field.doctype == PS}
			masked = pcal_gate.masked_fields("Receivable")
			self.assertTrue(expected)
			self.assertEqual({field.fieldname for field in masked if field.doctype == PS}, expected)
			data = api_v2.get_context(self.fx.company)["data"]
			self.assertEqual(data["access"]["receivable"], FORBIDDEN_SIDE)
			self.assertFalse(data["can_export"]["receivable"])
		self.assert_user_restored()

	def _check_due_date_masks(self, *, native):
		for doctype in (PI, SI, PS):
			self.fx.hide_field(doctype, "due_date", native=native)
		user = self.fx.mask_user()
		with self.fx.as_mask_user(user), patch.object(frappe.local, "lang", "en"):
			result = api_v2.get_context(self.fx.company)
			labels = {
				doctype: frappe._(frappe.get_meta(doctype).get_label("due_date")) for doctype in (PI, SI, PS)
			}
		self.assert_user_restored()
		self.assertTrue(result["ok"], result.get("code"))
		for side, invoice in (("payable", PI), ("receivable", SI)):
			with self.subTest(side=side):
				self.assertEqual(
					result["data"]["access"][side],
					{
						"status": "ok",
						"masked": [
							{"doctype": doctype, "fieldname": "due_date", "label": labels[doctype]}
							for doctype in (invoice, PS)
						],
						"hidden": {"due_basis": [invoice]},
					},
				)
