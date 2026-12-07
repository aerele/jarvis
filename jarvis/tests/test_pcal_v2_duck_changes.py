# PLAN-QUESTION: D2 already owns the Deleted Document version check. D4 reuses it.
# PLAN-QUESTION: D3 already reads the build watermark through source. D4 keeps that entry point in place.
# PLAN-QUESTION: Some v16 sites have no RAL modified index. D4 bounds the full parent scan on those sites.
"""R1c-AC63. Find changed invoice keys and bound the cost of the request scan."""

import json
from contextlib import nullcontext
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe

from jarvis.payment_calendar.duck import changes, gate, source
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.open_index import change_sources, jobs
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_fixtures import V2Fixtures, _setting

SI, PI = "Sales Invoice", "Purchase Invoice"
AR, AP = "Receivable", "Payable"
NOW = datetime(2097, 1, 2, 12)
BEFORE = NOW - timedelta(hours=1)


class TestDuckChangeLimits(TestCase):
	def test_job_count_timeout_reraises(self):
		meter = RowMeter(None)
		scan = changes._Scan("fixture", NOW, 20, meter, None)
		with self.assertRaises(frappe.QueryTimeoutError), scan._charge_on_timeout(10):
			raise frappe.QueryTimeoutError
		self.assertEqual(meter.spent, 0)

	def test_request_count_timeout_still_overflow(self):
		meter = RowMeter(100)
		scan = changes._Scan("fixture", NOW, 20, meter, 10)
		with self.assertRaises(changes.Overflow), scan._charge_on_timeout(10):
			raise frappe.QueryTimeoutError
		self.assertEqual(meter.spent, 10)

	def test_one_turn_watermark(self):
		self.assertIs(source.turn_watermark, changes.turn_watermark)


class TestDuckChanges(TestCase):
	def setUp(self):
		require_calendar_test_site()
		gate.clear()
		frappe.db.savepoint("duck_changes")
		self.addCleanup(frappe.db.rollback, save_point="duck_changes")
		self.prefix = f"_JPC2_{uuid4().hex[:12]}"
		self.company = f"{self.prefix}-company"

	def insert(self, table, **fields):
		columns = ", ".join(f"`{name}`" for name in fields)
		values = ", ".join("%s" for _ in fields)
		frappe.db.sql(f"INSERT INTO `tab{table}` ({columns}) VALUES ({values})", tuple(fields.values()))

	def ple(self, suffix, kind, invoice, against_kind=None, against=None):
		self.insert(
			change_sources.PLE,
			name=f"{self.prefix}-{suffix}",
			creation=NOW,
			modified=NOW,
			company=self.company,
			voucher_type=kind,
			voucher_no=invoice,
			against_voucher_type=against_kind,
			against_voucher_no=against,
		)

	def ral(self, *items, status=1):
		name = f"{self.prefix}-ral-{status}"
		self.insert(
			change_sources.RAL,
			name=name,
			company=self.company,
			docstatus=status,
			creation=BEFORE,
			modified=NOW,
		)
		for index, (kind, invoice) in enumerate(items):
			self.insert(
				"Repost Accounting Ledger Items",
				name=f"{name}-{index}",
				parent=name,
				parenttype=change_sources.RAL,
				parentfield="items",
				voucher_type=kind,
				voucher_no=invoice,
			)

	def deleted(self, suffix, docstatus, company, *, creation=NOW, modified=NOW):
		name = f"{self.prefix}-{suffix}"
		self.insert(
			"Deleted Document",
			name=name,
			deleted_name=name,
			deleted_doctype=SI,
			creation=creation,
			modified=modified,
			data=json.dumps({"company": company, "docstatus": docstatus}),
		)
		return name

	def read(self, cap=20, **options):
		return changes.changed_set(self.company, NOW, cap, meter=RowMeter(None), **options)

	def test_changed_set_union_and_cap_plus_one(self):
		credit, original, against, ral_only = (
			f"{self.prefix}-{suffix}" for suffix in ("cr", "inv", "ag", "ral")
		)
		self.insert(SI, name=credit, company=self.company, docstatus=1, is_return=1, return_against=original)
		self.ple("credit", SI, credit, PI, against)
		self.ple("duplicate", SI, credit)
		for index in range(5):
			self.ple(f"pay-{index}", "Payment Entry", f"pay-{index}", SI, f"paid-{index}")
		self.ral((PI, ral_only), (SI, original))
		deleted = self.deleted("cancelled", 2, self.company)
		expected = {(AR, credit), (AR, original), (AP, against), (AP, ral_only), (AR, deleted)}
		with patch.object(change_sources, "PAGE_LIMIT", 1):
			self.assertEqual(self.read(cap=5), frozenset(expected))
			self.assertIsInstance(self.read(cap=4), changes.Overflow)
			self.assertEqual(self.read(cap=5, scan_cap=20_000), frozenset(expected))

	def test_ral_items_only_si_pi_enter(self):
		name = f"{self.prefix}-invoice"
		self.ral(("Journal Entry", f"{self.prefix}-je"), (SI, name), (PI, name))
		self.ral((PI, f"{self.prefix}-draft"), status=0)
		self.assertEqual(self.read(), frozenset({(AR, name), (AP, name)}))

	def test_deleted_cancelled_invoice_removed(self):
		fx = V2Fixtures(self.prefix)
		has_immutable = frappe.get_meta("Accounts Settings").has_field("enable_immutable_ledger")
		mode = fx.immutable_ledger(False) if has_immutable else nullcontext()
		with mode, _setting("Accounts Settings", "delete_linked_ledger_entries", 1):
			invoice = fx.cancel_with_payment_unlink(fx.invoice(terms=0))
			invoice.delete()
		self.assertFalse(frappe.db.exists(SI, invoice.name))
		self.assertFalse(
			frappe.db.exists(change_sources.PLE, {"company": fx.company, "voucher_no": invoice.name})
		)
		frappe.db.sql(
			"UPDATE `tabDeleted Document` SET creation = %s, modified = %s "
			"WHERE deleted_doctype = %s AND deleted_name = %s",
			(NOW, NOW, SI, invoice.name),
		)
		result = changes.changed_set(fx.company, NOW, 20, meter=RowMeter(None))
		self.assertIn((AR, invoice.name), result)

	def test_deleted_draft_and_other_company_not_in_set(self):
		cancelled = self.deleted("cancelled", 2, self.company)
		self.deleted("draft", 0, self.company)
		self.deleted("other", 2, f"{self.prefix}-other")
		self.assertEqual(self.read(), frozenset({(AR, cancelled)}))

	def test_deleted_document_column_by_version(self):
		name = self.deleted("moved", 2, self.company, creation=BEFORE, modified=NOW)
		for major, column, expected in (("15", "modified", {(AR, name)}), ("16", "creation", set())):
			with self.subTest(major=major), patch.object(jobs, "major", return_value=major):
				self.assertEqual(changes.deleted_doc_column(), column)
				self.assertEqual(self.read(), frozenset(expected))

	@patch.object(changes._Scan, "_ral_parents", return_value=())
	def test_changed_set_count_then_read_charged_full_count_overflow(self, _ral_parents):
		self.deleted("first", 2, self.company)
		self.deleted("second", 0, self.company)
		sql = frappe.db.sql
		with patch.object(frappe.db, "sql", wraps=sql) as spy:
			meter = RowMeter(100)
			result = changes.changed_set(self.company, NOW, 20, meter=meter, scan_cap=10)
		self.assertEqual(len(result), 1)
		self.assertEqual(meter.spent, 4)
		queries = [call.args[0] for call in spy.call_args_list if "`tabDeleted Document`" in call.args[0]]
		self.assertEqual(len(queries), 2)
		self.assertIn("SELECT COUNT(*)", queries[0])
		self.assertNotIn("JSON_VALUE", queries[0])
		self.assertIn("JSON_VALUE", queries[1])
		self.assertTrue(all(query.startswith("SET STATEMENT") for query in queries))
		for budget, scan_cap in ((4, 10), (100, 2)):
			with self.subTest(budget=budget, scan_cap=scan_cap):
				meter = RowMeter(budget)
				result = changes.changed_set(self.company, NOW, 20, meter=meter, scan_cap=scan_cap)
				self.assertIsInstance(result, changes.Overflow)
				self.assertEqual(meter.spent, 2)

	@patch.object(changes._Scan, "_ral_parents", return_value=())
	def test_request_timeout_retains_count_spend(self, _ral_parents):
		self.deleted("timeout", 2, self.company)
		sql = frappe.db.sql

		def timeout(query, *args, **kwargs):
			if "`tabDeleted Document`" in query and "JSON_VALUE" in query:
				raise frappe.QueryTimeoutError
			return sql(query, *args, **kwargs)

		meter = RowMeter(100)
		with patch.object(frappe.db, "sql", side_effect=timeout):
			result = changes.changed_set(self.company, NOW, 20, meter=meter, scan_cap=10)
		self.assertIsInstance(result, changes.Overflow)
		self.assertEqual(meter.spent, 2)

	@patch.object(changes._Scan, "_ral_parents", return_value=())
	def test_request_count_timeout_charges_count_limit(self, _ral_parents):
		sql = frappe.db.sql

		def timeout(query, *args, **kwargs):
			if "`tabDeleted Document`" in query:
				self.assertIn("SELECT COUNT(*)", query)
				raise frappe.QueryTimeoutError
			return sql(query, *args, **kwargs)

		meter = RowMeter(12)
		with patch.object(frappe.db, "sql", side_effect=timeout):
			result = changes.changed_set(self.company, NOW, 20, meter=meter, scan_cap=10)
		self.assertIsInstance(result, changes.Overflow)
		self.assertEqual(meter.spent, 6)

	def test_turn_watermark_uses_ple_then_clock(self):
		with (
			patch.object(change_sources, "next_watermark", side_effect=(BEFORE, None)) as measure,
			patch.object(changes, "now_datetime", return_value=NOW),
		):
			self.assertEqual(changes.turn_watermark(), BEFORE)
			self.assertEqual(changes.turn_watermark(), NOW)
		self.assertEqual([call.args for call in measure.call_args_list], [(None, "ple"), (None, "ple")])
