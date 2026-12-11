"""Test source profiles and reader pins on supported framework versions."""

from unittest import TestCase
from unittest.mock import patch

import erpnext
import frappe

from jarvis.payment_calendar import compatibility
from jarvis.payment_calendar.errors import (
	CalendarSourceUnavailable,
)


class TestPaymentCalendarCompatibility(TestCase):
	def test_earlier_audited_source_revisions_stay_accepted(self):
		profiles = compatibility._PROFILES
		self.assertIn(
			"da22739f601983c4070b44a73bdefb683286145aefc89c2374f684aed32bd0f3",
			profiles["16"].payment_schedule_hashes,
		)
		self.assertIn(
			"fb85c419791fe15830f0d5794782897914a4946ef75c0c90972c65145ce07a77",
			profiles["15"].payment_schedule_hashes,
		)
		self.assertEqual(len(profiles["16"].payment_schedule_hashes), 2)
		self.assertEqual(len(profiles["15"].payment_schedule_hashes), 3)

	def test_matching_supported_framework_pairs_select_the_audited_profile(self):
		for major in ("15", "16"):
			with (
				self.subTest(major=major),
				patch.object(frappe, "__version__", major + ".0.0"),
				patch.object(erpnext, "__version__", major + ".0.0"),
			):
				self.assertIs(compatibility.source_profile(), compatibility._PROFILES[major])

	def test_unknown_and_mixed_framework_pairs_are_rejected(self):
		for framework, accounting in (("14", "14"), ("17", "17"), ("15", "16"), ("16", "15")):
			with (
				self.subTest(framework=framework, accounting=accounting),
				patch.object(frappe, "__version__", framework + ".0.0"),
				patch.object(erpnext, "__version__", accounting + ".0.0"),
				self.assertRaises(CalendarSourceUnavailable),
			):
				compatibility.source_profile()

	def test_reader_pins_match_installed_source(self):
		"""Deliberate tripwire: any edit of a pinned upstream source needs a fresh audit of the reader."""
		drifted = compatibility.reader_pin_drift()
		self.assertEqual(
			drifted,
			[],
			"Reader pins drifted; audit each and update _READER_PINS:\n"
			+ "\n".join(f"{name} {compatibility.qualified_source_hash(name)}" for name in drifted),
		)

	def test_reader_pins_cover_the_audited_upstream_names(self):
		pinned = set(compatibility._READER_PINS["16"])
		rpr = "erpnext.accounts.report.accounts_receivable.accounts_receivable.ReceivablePayableReport."
		for method in (
			"get_data",
			"get_invoice_details",
			"init_voucher_balance",
			"get_voucher_balance",
			"update_voucher_balance",
			"prepare_conditions",
			"add_common_filters",
			"exclude_employee_transaction",
			"prepare_ple_query",
			"build_data",
			"get_return_entries",
			"fetch_ple_in_buffered_cursor",
			"fetch_ple_in_unbuffered_cursor",
			"build_delivery_note_map",
		):
			self.assertIn(rpr + method, pinned)
		self.assertIn("erpnext.accounts.utils.update_voucher_outstanding", pinned)
		self.assertIn("erpnext.accounts.utils.build_qb_match_conditions", pinned)
		self.assertIn("frappe.desk.query_report.get_filtered_data", pinned)
		restriction = "erpnext.stock.doctype.company_restriction.company_restriction."
		for function in (
			"get_permission_query_conditions",
			"has_permission",
			"get_inherited_permission_query_conditions",
			"has_inherited_permission",
		):
			self.assertIn(restriction + function, pinned)

	def test_qualified_source_hash_resolves_functions_and_methods(self):
		from hashlib import sha256
		from inspect import getsource

		from erpnext.accounts.report.accounts_receivable.accounts_receivable import ReceivablePayableReport
		from erpnext.accounts.utils import update_voucher_outstanding

		qualified = "erpnext.accounts.utils.update_voucher_outstanding"
		self.assertEqual(
			compatibility.qualified_source_hash(qualified),
			sha256(getsource(update_voucher_outstanding).encode()).hexdigest(),
		)
		method = (
			"erpnext.accounts.report.accounts_receivable.accounts_receivable.ReceivablePayableReport.get_data"
		)
		self.assertEqual(
			compatibility.qualified_source_hash(method),
			sha256(getsource(ReceivablePayableReport.get_data).encode()).hexdigest(),
		)

	def test_qualified_source_hash_is_none_for_anything_unreadable(self):
		for qualified in (
			"jarvis_no_such_module.function",
			"erpnext.accounts.utils.jarvis_no_such_function",
			"erpnext.accounts.report.accounts_receivable.accounts_receivable.NoClass.get_data",
			"erpnext.accounts.utils.__name__",
		):
			with self.subTest(qualified=qualified):
				self.assertIsNone(compatibility.qualified_source_hash(qualified))
		with patch.object(compatibility, "getsource", side_effect=OSError):
			self.assertIsNone(
				compatibility.qualified_source_hash("erpnext.accounts.utils.update_voucher_outstanding")
			)

	def test_reader_pin_drift_lists_unknown_and_unreadable_sources(self):
		major = erpnext.__version__.split(".")[0]
		name = "erpnext.accounts.utils.update_voucher_outstanding"
		pins = {major: {**compatibility._READER_PINS[major], name: ("unknown",)}}
		with patch.object(compatibility, "_READER_PINS", pins):
			self.assertEqual(compatibility.reader_pin_drift(), [name])
			self.assertEqual(compatibility.reader_pin_drift([name]), [name])
			self.assertEqual(
				compatibility.reader_pin_drift(["erpnext.accounts.utils.no_pin"]),
				["erpnext.accounts.utils.no_pin"],
			)
		with patch.object(compatibility, "getsource", side_effect=OSError):
			self.assertEqual(compatibility.reader_pin_drift(), sorted(compatibility._READER_PINS[major]))

	def test_the_reader_majors_have_a_pin_entry_each(self):
		self.assertEqual(set(compatibility._READER_PINS), {"15", "16"})
		self.assertEqual(set(compatibility._PROFILES), set(compatibility._READER_PINS))

	def test_the_v15_pins_are_the_audited_set(self):
		pins15, pins16 = compatibility._READER_PINS["15"], compatibility._READER_PINS["16"]
		rpr = compatibility._RPR
		sales_person = rpr + "get_sales_invoices_or_customers_based_on_sales_person"
		different = {
			rpr + "get_invoice_details",
			rpr + "get_voucher_balance",
			rpr + "update_voucher_balance",
			rpr + "prepare_ple_query",
			"erpnext.accounts.utils.update_voucher_outstanding",
			"frappe.desk.query_report.get_filtered_data",
		}
		restriction = {name for name in pins16 if name.startswith(compatibility._RESTRICTION)}
		self.assertEqual(len(restriction), 4)
		# 11 names hold the v16 hash byte for byte, 6 have their own v15 hash, the 4 Company Restriction names
		# are absent, and the sales-person method is pinned on 15 only.
		self.assertEqual(set(pins15), (set(pins16) - restriction) | {sales_person})
		self.assertEqual(len(pins15), 18)
		# The six names with their own v15 hash share no hash with v16; the other eleven are held by the frozen
		# v15 table (`test_the_v15_pin_table_is_frozen`), not by equality with the v16 table.
		for name in different:
			with self.subTest(name=name):
				self.assertTrue(set(pins15[name]).isdisjoint(pins16[name]))
		self.assertNotIn(sales_person, pins16)
		for name, hashes in pins15.items():
			self.assertTrue(all(len(h) == 64 for h in hashes), name)

	def test_the_v15_pin_table_is_frozen(self):
		"""Accepting a hash on v15 is an explicit act: a v16 bump must not change this table. A v15 audit
		edits `_READER_PINS["15"]` and this list together."""
		frozen = {
			"RPR.add_common_filters": "f7b280f065d52e374db14a6183be68069d7e500b0ce14fdfcb7442a1c5fbfe92",
			"RPR.build_data": "e06946f70655cee1a4fee818b465e458e3c843c4c0d59758c1ea4177ecb702ab",
			"RPR.build_delivery_note_map": "3153088d774c46f36c57b34424a748cb077249e764128f511576737a8d58436a",
			"RPR.exclude_employee_transaction": "5b498a34caa9b23773d103175623632ea031c9242262ce305882db5f8dfcac22",
			"RPR.fetch_ple_in_buffered_cursor": "fe84993c128d7c411eb243335c4ef546a3fc2f0a64f0e45a95c6205156b6be7c",
			"RPR.fetch_ple_in_unbuffered_cursor": "96bc3244934f4f9cff91f7fe77b03125a377aa517e5adf072125922127584987",
			"RPR.get_data": "6afcb9e48b38f40c5574240d767dc85faf9a4ef09638edf46c0609776997f66b",
			"RPR.get_invoice_details": "79ab617c073047453ce871043b2a841214c752e13c0f42ebe5440bc766a718ec",
			"RPR.get_return_entries": "1aad0cf0bdeaa4d8d32ca0b90cb4842b37181cb8fa6e6d99169d7e014001ba9b",
			"RPR.get_sales_invoices_or_customers_based_on_sales_person": "84b0d9e0911c0852dfb7ef3ca8f9078b416d4b4aeed6762881ba72b5d10a2df7",
			"RPR.get_voucher_balance": "1d461ab0c95a7457fe390e9f64d40d53b63f74589d3a6c8813c42a8783bdcafc",
			"RPR.init_voucher_balance": "50fcf1862bf45c96f57b29dc6aa07d91a70430730a95865a6a62db439c7b3c40",
			"RPR.prepare_conditions": "ef00919561052e62486aa0bab3468b17852a2e7777fb6ab62aceb41edbeba640",
			"RPR.prepare_ple_query": "94b47138ad673ff5e0c5b680dc8a56a8e1ff2bfb727db0dbb68c56c861a89c2f",
			"RPR.update_voucher_balance": "66dd18271f46dc12fae93fdec785a13ffcf59bfe803c7ad919953aa5688a7e68",
			"erpnext.accounts.utils.build_qb_match_conditions": "191620a81236486bbb1352187da7ba676d15d96b18577dc296d92e997d31d2c7",
			"frappe.desk.query_report.get_filtered_data": "e7de6960c554461e44bab4fc3cb7571bb9bb1b1e4e45f23818d55deb1a541258",
		}
		expected = {name: (value,) for name, value in frozen.items()}
		expected["erpnext.accounts.utils.update_voucher_outstanding"] = (
			"b9d1661975d5d923ae72bae2216847dcf45a4b11d7dc9e61fe4e32398c079461",
			"87e5f389d7bdac5fe0b2203080b9b401e94a3d25ac970b5c8a1d7ae66b7488b2",
		)
		actual = {
			name.replace(compatibility._RPR, "RPR."): hashes
			for name, hashes in compatibility._READER_PINS["15"].items()
		}
		self.assertEqual(actual, expected)

	def test_the_v16_pin_table_is_frozen(self):
		"""S6 must not change what is accepted on v16: the whole table, name by name, is written out here."""
		frozen = {
			"RPR.add_common_filters": "f7b280f065d52e374db14a6183be68069d7e500b0ce14fdfcb7442a1c5fbfe92",
			"RPR.build_data": "e06946f70655cee1a4fee818b465e458e3c843c4c0d59758c1ea4177ecb702ab",
			"RPR.build_delivery_note_map": "3153088d774c46f36c57b34424a748cb077249e764128f511576737a8d58436a",
			"RPR.exclude_employee_transaction": "5b498a34caa9b23773d103175623632ea031c9242262ce305882db5f8dfcac22",
			"RPR.fetch_ple_in_buffered_cursor": "fe84993c128d7c411eb243335c4ef546a3fc2f0a64f0e45a95c6205156b6be7c",
			"RPR.fetch_ple_in_unbuffered_cursor": "96bc3244934f4f9cff91f7fe77b03125a377aa517e5adf072125922127584987",
			"RPR.get_data": "6afcb9e48b38f40c5574240d767dc85faf9a4ef09638edf46c0609776997f66b",
			"RPR.get_invoice_details": "775e7c1262eeb713c91dcaa24279a48c1eced03768ed904a53a5362a3d187ef9",
			"RPR.get_return_entries": "1aad0cf0bdeaa4d8d32ca0b90cb4842b37181cb8fa6e6d99169d7e014001ba9b",
			"RPR.get_voucher_balance": "85c6747e59c247caa53a0d2c8b6709d5e81fd4c4d73d7097f6e0b0740ce950f2",
			"RPR.init_voucher_balance": "50fcf1862bf45c96f57b29dc6aa07d91a70430730a95865a6a62db439c7b3c40",
			"RPR.prepare_conditions": "ef00919561052e62486aa0bab3468b17852a2e7777fb6ab62aceb41edbeba640",
			"RPR.prepare_ple_query": "9e431342f355878cb768683aac464ebaf2d8e9485e652ebe2aa3371386f5e974",
			"RPR.update_voucher_balance": "5bdcfc25d6b2a49949469b1c782c21d22d2cc11403e3948cacd82e702dc8d4d0",
			"erpnext.accounts.utils.build_qb_match_conditions": "191620a81236486bbb1352187da7ba676d15d96b18577dc296d92e997d31d2c7",
			"erpnext.accounts.utils.update_voucher_outstanding": "a1796c5b901bfa6ad5493c04dfe213fb21520473794dd77090909f6ab2ac8196",
			"RESTRICTION.get_inherited_permission_query_conditions": "e325af70ec524ddd4c8ee94108b9504b367e02b0ca524ff15ab13e6d3f936749",
			"RESTRICTION.get_permission_query_conditions": "2b3c4cece676fea27a11739b1204f0657d04f0654c0c2b708413d6608244960f",
			"RESTRICTION.has_inherited_permission": "f944694dddd8567c796442b2f399a9da09b77a976c527b6933b11dc53e9d2ff7",
			"RESTRICTION.has_permission": "914bbd15fcee2abea64077347613cac3324044ce9a0304896347772655ae33c4",
			"frappe.desk.query_report.get_filtered_data": "da077a20feb39ce209213809cf6bc577867a9b17d0810430ebca9414edfbdfa0",
		}
		actual = {
			name.replace(compatibility._RPR, "RPR.").replace(
				compatibility._RESTRICTION, "RESTRICTION."
			): hashes
			for name, hashes in compatibility._READER_PINS["16"].items()
		}
		self.assertEqual(actual, {name: (value,) for name, value in frozen.items()})

	def test_reader_pin_drift_reads_the_entry_of_the_installed_major(self):
		for major in ("15", "16"):
			with (
				self.subTest(major=major),
				patch.object(frappe, "__version__", major + ".0.0"),
				patch.object(erpnext, "__version__", major + ".0.0"),
				patch.object(
					compatibility,
					"qualified_source_hash",
					side_effect=lambda name, major=major: compatibility._READER_PINS[major][name][0],
				),
			):
				self.assertEqual(compatibility.reader_pin_drift(), [])

	def test_a_major_outside_the_reader_majors_drifts_every_name(self):
		for major in ("14", "17"):
			with self.subTest(major=major), patch.object(erpnext, "__version__", major + ".0.0"):
				every_name = {name for entry in compatibility._READER_PINS.values() for name in entry}
				self.assertEqual(compatibility.reader_pin_drift(), sorted(every_name))
