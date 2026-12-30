"""R1a-AC80: the change sources of the open-item index delta (design 4.2; plan T8; BN-10).

Real ERPNext vouchers (C5 fixtures) are made inside the test's transaction. A test sets the `creation` and
`modified` of ledger rows by SQL to place them in time; every row rolls back with its test.

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_change_sources
"""

import re
from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import now_datetime

from jarvis.payment_calendar.open_index import change_sources as cs
from jarvis.payment_calendar.open_index.constants import OVERLAP
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_majors import major_only

PLE = "Payment Ledger Entry"
HOUR = timedelta(hours=1)


def _ledger_setting(fx, on: bool):
	"""`Accounts Settings.enable_immutable_ledger` pinned to `on`; v15 has no such field."""
	if not frappe.get_meta("Accounts Settings").has_field("enable_immutable_ledger"):
		return nullcontext()
	return fx.immutable_ledger(on)


def _base_time():
	"""Now without microseconds: stable to compare."""
	return now_datetime().replace(microsecond=0)


class ChangeSourcesCase(TestCase):
	@classmethod
	def setUpClass(cls) -> None:
		require_calendar_test_site()
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.addClassCleanup(frappe.db.rollback)  # the class companies were never committed
		cls.fx = _fixtures()
		cls.other = _fixtures()
		cls.enterClassContext(
			_ledger_setting(cls.fx, False)
		)  # v16: a cancel delinks; the site value never leaks in

	def setUp(self) -> None:
		savepoint = "pcal_v2_change_sources"
		frappe.db.savepoint(savepoint)
		self.addCleanup(frappe.db.rollback, save_point=savepoint)
		cs._COLUMN_OK.clear()
		self.addCleanup(cs._COLUMN_OK.clear)
		self.statements = []
		self.row_counts = []
		real = cs._select

		def record(sql, values):
			self.statements.append((sql, values))
			rows = real(sql, values)
			self.row_counts.append(len(rows))
			return rows

		patcher = patch.object(cs, "_select", record)
		patcher.start()
		self.addCleanup(patcher.stop)

	# -- helpers -------------------------------------------------------------------------------

	def ple_names(self, fx=None) -> list[str]:
		return frappe.get_all(
			PLE, filters={"company": (fx or self.fx).company}, pluck="name", order_by="name"
		)

	def stamp(self, names, when) -> None:
		"""Place ledger rows at `when` on both change columns."""
		if names:
			frappe.db.sql(
				f"UPDATE `tab{PLE}` SET creation = %s, modified = %s WHERE name IN %s",
				(when, when, tuple(names)),
			)

	def stamp_all(self, when, fx=None) -> None:
		self.stamp(self.ple_names(fx), when)

	def invoice_and_payments(self, fx=None, payments=1):
		fx = fx or self.fx
		invoice = fx.invoice(terms=0)
		return invoice, [fx.payment_entry(invoice, amount=Decimal("1")) for _ in range(payments)]

	def repost_draft(self, company, *vouchers):
		from erpnext.accounts.doctype.repost_accounting_ledger.repost_accounting_ledger import (
			get_allowed_types_from_settings,
		)

		allowed = set(get_allowed_types_from_settings())
		needs_flag = frappe.get_meta("Repost Allowed Types").has_field("allowed")
		parent = "Repost Accounting Ledger Settings" if needs_flag else "Accounts Settings"
		field = "allowed_types" if needs_flag else "repost_allowed_types"
		settings = frappe.get_doc(parent)
		for voucher_type in sorted({doc.doctype for doc in vouchers} - allowed):
			values = {"document_type": voucher_type}
			if needs_flag:
				values["allowed"] = 1
			# Seed the allowlist within the savepoint without running the settings controller.
			settings.append(field, values).db_insert()
		return frappe.new_doc(
			"Repost Accounting Ledger",
			company=company,
			vouchers=[{"voucher_type": doc.doctype, "voucher_no": doc.name} for doc in vouchers],
		).insert()

	def read_all(self, company, run_from, limit):
		"""Every page of source 1 from `run_from`, by the keyset the way a run pages."""
		pages, after = [], None
		while True:
			page = cs.read_ple(company, run_from, after=after, limit=limit)
			pages.append(page)
			if not page.more:
				return pages
			after = page.last

	# -- fixtures ------------------------------------------------------------------------------

	def test_fixture_imports_resolve(self):
		from jarvis.tests import pcal_v2_fixtures

		for name in (
			"invoice",
			"payment_entry",
			"unreconcile_payment",
			"cancel_with_payment_unlink",
			"immutable_ledger",
		):
			self.assertTrue(callable(getattr(pcal_v2_fixtures.V2Fixtures, name)), name)
		self.assertTrue(frappe.db.exists("Company", self.fx.company))

	# -- change column --------------------------------------------------------------------------

	@major_only("16", pair="test_change_column_per_major_v15")
	def test_change_column_per_major(self):
		self.assertEqual(frappe.get_meta(PLE).sort_field, "creation")
		self.assertEqual(cs.change_column(PLE), "creation")
		self.assertEqual(cs.change_column("Unreconcile Payment"), "modified")
		self.assertEqual(cs.change_column("Repost Accounting Ledger"), "modified")

	@major_only("15", pair="test_change_column_per_major")
	def test_change_column_per_major_v15(self):
		self.assertEqual(frappe.get_meta(PLE).sort_field, "modified")
		self.assertEqual(cs.change_column(PLE), "modified")

	def test_missing_index_refuses(self):
		with patch.object(frappe.db, "get_column_index", return_value=None):
			with self.assertRaises(cs.SourceContractUnavailable) as caught:
				cs.read_ple(self.fx.company, _base_time())
			self.assertEqual(caught.exception.code, "source_contract_unavailable")
			with self.assertRaises(cs.SourceContractUnavailable):
				cs.read_invoice_ple(self.fx.company, _base_time())
			with self.assertRaises(cs.SourceContractUnavailable):
				cs.site_max_change("ple")
			with self.assertRaises(cs.SourceContractUnavailable):
				cs.count_vouchers_bounded(self.fx.company, _base_time(), 10)
		self.assertEqual(self.statements, [], "no read may run without the index: that would scan the table")

	def test_unusable_sort_field_refuses(self):
		meta = frappe.get_meta(PLE)
		with patch.object(meta, "sort_field", "name"), patch.object(frappe, "get_meta", return_value=meta):
			with self.assertRaises(cs.SourceContractUnavailable):
				cs.change_column(PLE)

	# -- keyset ---------------------------------------------------------------------------------

	def test_keyset_predicate_form(self):
		cs.read_ple(self.fx.company, _base_time(), after=(_base_time(), "X"), limit=10)
		cs.read_invoice_ple(self.fx.company, _base_time(), after=(_base_time(), "X"), limit=10)
		column = cs.change_column(PLE)
		self.assertEqual(len(self.statements), 2)
		for sql, _values in self.statements:
			flat = " ".join(sql.split())
			expanded = re.search(
				rf"\({column} > %\((\w+)\)s OR \({column} = %\(\1\)s AND name > %\((\w+)\)s\)\)", flat
			)
			self.assertTrue(expanded, flat)
			self.assertIn(f"{column} >= %(run_from)s", flat)
			self.assertIn("company = %(company)s", flat)
			self.assertNotRegex(
				flat, rf"\(\s*{column}\s*,\s*name\s*\)", "a row-value tuple sorts the whole company"
			)
			self.assertNotIn("ROW(", flat.upper())
			self.assertIn(f"ORDER BY {column}, name", flat)

	def test_keyset_same_timestamp_tail(self):
		_invoice, _payments = self.invoice_and_payments(payments=4)
		names = self.ple_names()
		self.assertGreaterEqual(len(names), 5)
		moment = _base_time() - HOUR
		self.stamp_all(moment)  # one timestamp for every row: the tail is larger than a slice
		pages = self.read_all(self.fx.company, moment - OVERLAP, limit=2)
		seen = [row["name"] for page in pages for row in page.rows]
		self.assertEqual(sorted(seen), names)
		self.assertEqual(len(seen), len(set(seen)), "a row was read twice")
		# A full last page asks for one more read (an empty one); a short last page ends the run.
		self.assertEqual(len(pages), -(-len(names) // 2) + (0 if len(names) % 2 else 1))

	def test_keyset_orders_by_change_then_name(self):
		self.invoice_and_payments(payments=2)
		names = self.ple_names()
		base = _base_time() - HOUR
		self.stamp(names[:2], base)
		self.stamp(names[2:], base - timedelta(minutes=5))
		page = cs.read_ple(self.fx.company, base - OVERLAP, limit=100)
		pairs = [(row["change"], row["name"]) for row in page.rows]
		self.assertEqual(pairs, sorted(pairs))
		self.assertEqual(page.last, pairs[-1])
		self.assertEqual(page.max_change, pairs[-1][0])
		self.assertFalse(page.more)

	def test_row_at_run_from_included(self):
		self.invoice_and_payments()
		names = self.ple_names()
		edge = _base_time() - HOUR
		self.stamp(names[:1], edge)
		self.stamp(names[1:], edge - timedelta(seconds=1))
		page = cs.read_ple(self.fx.company, edge)
		self.assertEqual([row["name"] for row in page.rows], names[:1])
		page = cs.read_ple(self.fx.company, edge + timedelta(microseconds=1))
		self.assertEqual(page.rows, [])

	def test_late_commit_inside_overlap(self):
		"""A row committed late carries an old change value: the overlap still reads it (4.2)."""
		self.invoice_and_payments()
		names = self.ple_names()
		wm = _base_time() - HOUR
		late, too_late = names[0], names[1]
		self.stamp([late], wm - timedelta(hours=3))  # inside the 4 h overlap
		self.stamp([too_late], wm - OVERLAP - timedelta(minutes=1))
		self.stamp(names[2:], wm - timedelta(days=2))
		page = cs.read_ple(self.fx.company, cs.run_from(wm))
		self.assertEqual([row["name"] for row in page.rows], [late])
		# Without the overlap (run_from = wm) the late row is lost: the mutation this test kills.
		self.assertEqual(cs.read_ple(self.fx.company, wm).rows, [])

	def test_dst_hour(self):
		"""Across the spring-forward gap a 2.8 h ledger transaction (POS merge) is still inside the overlap."""
		wm = _base_time().replace(year=2026, month=3, day=8, hour=5, minute=30)  # naive New York, EDT
		# 05:30 EDT is 09:30 UTC. 2.8 h of real time earlier is 06:42 UTC = 01:42 EST on the naive clock.
		self.invoice_and_payments()
		names = self.ple_names()
		self.stamp(names[:1], wm.replace(hour=1, minute=42))
		self.stamp(names[1:], wm.replace(hour=0, minute=0))
		page = cs.read_ple(self.fx.company, cs.run_from(wm))
		self.assertEqual([row["name"] for row in page.rows], names[:1])
		# Fall-back: the naive clock repeats an hour, so run_from is only earlier than the real bound.
		fall = _base_time().replace(year=2026, month=11, day=1, hour=3, minute=0)
		self.assertLessEqual(cs.run_from(fall), fall - timedelta(hours=4))

	# -- watermark ------------------------------------------------------------------------------

	def test_future_row_capped(self):
		self.invoice_and_payments()
		names = self.ple_names()
		self.stamp(names[:1], now_datetime() + timedelta(days=3))
		self.stamp(names[1:], now_datetime() - HOUR)
		page = cs.read_ple(self.fx.company, now_datetime() - timedelta(days=1))
		self.assertGreater(page.max_change, now_datetime() + timedelta(days=2))
		before = now_datetime()
		wm = cs.next_watermark(page.max_change, "ple")
		self.assertLessEqual(before, wm)
		self.assertLessEqual(wm, now_datetime(), "one future row would freeze every later delta")

	def test_timezone_ny_db_utc(self):
		"""The cap uses the Frappe system clock, not the DB clock: a New York site on a UTC database."""
		self.invoice_and_payments()
		names = self.ple_names()
		with patch("frappe.utils.data.get_system_timezone", return_value="America/New_York"):
			ny_now = now_datetime()
			self.stamp(names[:1], ny_now + timedelta(hours=2))  # future in New York; past on a UTC clock
			self.stamp(names[1:], ny_now - timedelta(minutes=30))
			page = cs.read_ple(self.fx.company, ny_now - timedelta(hours=1))
			wm = cs.next_watermark(page.max_change, "ple")
			self.assertLessEqual(abs(wm - now_datetime()), timedelta(minutes=5))
			self.assertLess(wm, ny_now + HOUR)

	def test_empty_read_advances_to_site_max(self):
		"""A quiet company on a busy site: an empty read moves to the site's largest change value."""
		self.invoice_and_payments()
		self.stamp_all(_base_time() - timedelta(days=30))
		self.invoice_and_payments(self.other)
		busy = _base_time() - timedelta(minutes=10)
		self.stamp_all(busy, self.other)
		page = cs.read_ple(self.fx.company, cs.run_from(_base_time() - HOUR))
		self.assertEqual((page.rows, page.max_change, page.more), ([], None, False))
		wm = cs.next_watermark(page.max_change, "ple")
		self.assertGreaterEqual(wm, busy)
		self.assertEqual(wm, min(cs.site_max_change("ple"), now_datetime()))

	def test_site_max_change_per_source(self):
		self.invoice_and_payments()
		top = _base_time() - HOUR
		self.stamp_all(top)
		self.assertGreaterEqual(cs.site_max_change("ple"), top)
		self.assertEqual(cs.site_max_change("ple"), cs.site_max_change("invoice"))
		for source in ("unreconcile", "ral"):
			cs.site_max_change(source)  # small tables: no error, a datetime or None
		with self.assertRaises(ValueError):
			cs.site_max_change("nothing")

	# -- source 1 -------------------------------------------------------------------------------

	def test_cancel_gives_party(self):
		invoice = self.fx.invoice(terms=0)
		second = self.fx.invoice(terms=0)
		keep = self.fx.invoice(terms=0)
		payment = self.fx.payment_entry(keep, amount=Decimal("1"))
		self.stamp_all(_base_time() - timedelta(days=5))
		invoice.reload().cancel()
		second.reload().cancel()
		page = cs.read_ple(self.fx.company, cs.run_from(_base_time()))
		self.assertIn(("Sales Invoice", invoice.name), page.keys)
		self.assertIn(("Sales Invoice", second.name), page.keys)
		self.assertNotIn(("Sales Invoice", keep.name), page.keys)
		self.assertNotIn(("Payment Entry", payment.name), page.keys)
		party = ("Customer", self.fx.customer)
		self.assertEqual(cs.cancelled_parties(self.fx.company, page.rows), {party})
		self.assertEqual(cs.cancelled_parties(self.fx.company, page.rows, already={party}), set())
		unknown = [
			{
				"voucher_type": "Not A DocType",
				"voucher_no": "X",
				"against_voucher_type": "",
				"against_voucher_no": "",
				"party_type": "Customer",
				"party": "Nobody",
			}
		]
		self.assertEqual(cs.cancelled_parties(self.fx.company, unknown), set())

	def test_against_voucher_is_named(self):
		"""A new payment against an old invoice: the invoice is re-read too, for the read and for the count."""
		invoice, payments = self.invoice_and_payments()
		old = _base_time() - timedelta(days=5)
		frappe.db.sql(
			f"UPDATE `tab{PLE}` SET creation = %s, modified = %s WHERE company = %s AND voucher_no = %s",
			(old, old, self.fx.company, invoice.name),
		)
		run_from = cs.run_from(_base_time())
		page = cs.read_ple(self.fx.company, run_from)
		self.assertEqual([row["voucher_no"] for row in page.rows], [payments[0].name])
		self.assertEqual(page.keys, {("Payment Entry", payments[0].name), ("Sales Invoice", invoice.name)})
		self.assertEqual(cs.count_vouchers_bounded(self.fx.company, run_from, 10), 2)

	def test_source_one_never_filters_delinked(self):
		invoice = self.fx.invoice(terms=0)
		self.stamp_all(_base_time() - timedelta(days=5))
		with _ledger_setting(self.fx, False):  # TST-M1: delinking needs the immutable ledger off
			invoice.reload().cancel()
		page = cs.read_ple(self.fx.company, cs.run_from(_base_time()))
		self.assertTrue(page.rows)
		self.assertIn(1, [row["delinked"] for row in page.rows])
		for sql, _values in self.statements:
			self.assertNotIn("delinked =", " ".join(sql.split()))

	@major_only("16", pair="single:v15 has no immutable ledger setting")
	def test_immutable_ledger_cancel_seen(self):
		invoice = self.fx.invoice(terms=0)
		self.stamp_all(_base_time() - timedelta(days=5))
		with self.fx.immutable_ledger(True):
			invoice.reload().cancel()
		page = cs.read_ple(self.fx.company, cs.run_from(_base_time()))
		self.assertIn(("Sales Invoice", invoice.name), page.keys)
		self.assertTrue(page.rows)
		self.assertEqual({row["delinked"] for row in page.rows}, {0}, "reversal rows are plain rows")

	def test_invoice_wm_reads_submit_time_v16(self):
		"""An invoice drafted long ago and submitted now: its ledger rows carry the submit time (4.2)."""
		invoice, payments = self.invoice_and_payments()
		frappe.db.sql(
			"UPDATE `tabSales Invoice` SET creation = %s WHERE name = %s",
			(_base_time() - timedelta(days=60), invoice.name),
		)
		page = cs.read_invoice_ple(self.fx.company, cs.run_from(_base_time()))
		self.assertEqual(page.keys, {("Sales Invoice", invoice.name)})
		self.assertEqual({row["voucher_type"] for row in page.rows}, {"Sales Invoice"})
		self.assertNotIn(("Payment Entry", payments[0].name), page.keys)
		self.assertIn("voucher_type IN %(types)s", " ".join(self.statements[-1][0].split()))

	def test_invoice_read_covers_purchase_side(self):
		purchase = self.fx.invoice(side="Payable", terms=0)
		page = cs.read_invoice_ple(self.fx.company, cs.run_from(_base_time()))
		self.assertEqual(page.keys, {("Purchase Invoice", purchase.name)})

	# -- source 2 -------------------------------------------------------------------------------

	def test_unreconcile_draft_submitted_later(self):
		invoice, payments = self.invoice_and_payments()
		unreconcile = self.fx.unreconcile_payment(payments[0])
		# Drafted ten days ago, submitted now: `creation` is old, `modified` is new.
		frappe.db.sql(
			"UPDATE `tabUnreconcile Payment` SET creation = %s WHERE name = %s",
			(_base_time() - timedelta(days=10), unreconcile.name),
		)
		page = cs.read_unreconcile(self.fx.company, cs.run_from(_base_time()))
		self.assertEqual(page.keys, {("Payment Entry", payments[0].name), ("Sales Invoice", invoice.name)})
		self.assertEqual([row["name"] for row in page.rows], [unreconcile.name])
		self.assertEqual(
			page.max_change, frappe.db.get_value("Unreconcile Payment", unreconcile.name, "modified")
		)
		frappe.db.set_value("Unreconcile Payment", unreconcile.name, "docstatus", 0, update_modified=False)
		self.assertEqual(cs.read_unreconcile(self.fx.company, cs.run_from(_base_time())).rows, [])
		frappe.db.set_value("Unreconcile Payment", unreconcile.name, "docstatus", 2, update_modified=False)
		self.assertEqual(cs.read_unreconcile(self.fx.company, cs.run_from(_base_time())).rows, [])

	# -- source 6 -------------------------------------------------------------------------------

	def test_ral_vouchers(self):
		invoice, payments = self.invoice_and_payments()
		ral = self.repost_draft(self.fx.company, invoice, payments[0])
		self.assertEqual(
			cs.read_ral(self.fx.company, cs.run_from(_base_time())).rows, [], "a draft is no signal"
		)
		# Drafted long ago, submitted now (BN-10): the old `creation` must not hide it.
		frappe.db.sql(
			"UPDATE `tabRepost Accounting Ledger` SET docstatus = 1, creation = %s WHERE name = %s",
			(_base_time() - timedelta(days=20), ral.name),
		)
		page = cs.read_ral(self.fx.company, cs.run_from(_base_time()))
		self.assertEqual(page.keys, {("Sales Invoice", invoice.name), ("Payment Entry", payments[0].name)})
		self.assertEqual([row["name"] for row in page.rows], [ral.name])
		self.assertTrue(page.max_change)
		old = _base_time() - timedelta(days=1)
		frappe.db.sql(
			"UPDATE `tabRepost Accounting Ledger` SET modified = %s WHERE name = %s", (old, ral.name)
		)
		self.assertEqual(cs.read_ral(self.fx.company, cs.run_from(_base_time())).rows, [])
		self.assertEqual(cs.read_ral(self.fx.company, old).keys, page.keys)

	# -- EXPLAIN --------------------------------------------------------------------------------

	def test_explain_each_source_uses_index(self):
		"""Every statement of the PLE sources can use the change-column index (R0a map section 3).

		v16 has no `modified` index: sources 2 and 6 read small tables by `modified` and are exempt.
		"""
		self.invoice_and_payments()
		column = cs.change_column(PLE)
		cs.read_ple(self.fx.company, _base_time())
		cs.read_ple(self.fx.company, _base_time(), after=(_base_time(), "X"))
		cs.read_invoice_ple(self.fx.company, _base_time(), after=(_base_time(), "X"))
		cs.site_max_change("ple")
		self.assertEqual(len(self.statements), 4)
		for sql, values in self.statements:
			plan = frappe.db.sql(f"EXPLAIN {sql}", values, as_dict=True)
			ple_rows = [row for row in plan if row.table == "tabPayment Ledger Entry"]
			if ple_rows:
				self.assertIn(column, (ple_rows[0].possible_keys or ""), " ".join(sql.split()))
			else:
				self.assertIn("optimized away", " ".join(str(row.Extra) for row in plan))
		# PERF-m5: the keyset reads force the change index, so the tiny table cannot tempt the planner into the
		# company index and a filesort. The plan, as it runs, is a range read in index order.
		index = frappe.db.get_column_index(f"tab{PLE}", column).Key_name
		for sql, values in self.statements[:3]:
			self.assertIn(f"FORCE INDEX (`{index}`)", sql)
			plan = frappe.db.sql(f"EXPLAIN {sql}", values, as_dict=True)[0]
			self.assertEqual(plan.key, index)
			self.assertEqual(plan.type, "range")
			self.assertNotIn("filesort", str(plan.Extra), "ORDER BY change, name reads the index order")

	# -- threshold count ------------------------------------------------------------------------

	def test_threshold_count_bounded(self):
		self.invoice_and_payments()
		self.invoice_and_payments()
		run_from = cs.run_from(_base_time())
		exact = cs.count_vouchers_bounded(self.fx.company, run_from, 100)
		self.assertEqual(exact, 4)
		self.statements.clear()
		self.row_counts.clear()
		self.assertEqual(cs.count_vouchers_bounded(self.fx.company, run_from, 2), 3, "stops at limit + 1")
		for sql, values in self.statements:
			bound = re.search(r"LIMIT %\((\w+)\)s$", " ".join(sql.split()))
			self.assertTrue(bound, sql)
			self.assertEqual(values[bound.group(1)], 3)
		self.assertLessEqual(max(self.row_counts), 3, "a statement read more than limit + 1 rows")
		self.assertEqual(cs.count_vouchers_bounded(self.fx.company, run_from, 3), 4)
		self.assertEqual(cs.count_vouchers_bounded(self.fx.company, run_from, 4), 4)
		self.assertEqual(cs.count_vouchers_bounded(self.fx.company, run_from + timedelta(days=1), 4), 0)

	# -- isolation ------------------------------------------------------------------------------

	def test_company_isolation(self):
		invoice, payments = self.invoice_and_payments()
		theirs, their_payments = self.invoice_and_payments(self.other)
		unreconcile = self.other.unreconcile_payment(their_payments[0])
		ral = self.repost_draft(self.other.company, theirs)
		frappe.db.sql("UPDATE `tabRepost Accounting Ledger` SET docstatus = 1 WHERE name = %s", (ral.name,))
		since = cs.run_from(_base_time())
		mine = {("Sales Invoice", invoice.name), ("Payment Entry", payments[0].name)}
		ple = cs.read_ple(self.fx.company, since)
		self.assertEqual(ple.keys, mine)
		self.assertEqual(cs.read_invoice_ple(self.fx.company, since).keys, {("Sales Invoice", invoice.name)})
		self.assertEqual(cs.read_unreconcile(self.fx.company, since).rows, [])
		self.assertEqual(cs.read_ral(self.fx.company, since).rows, [])
		self.assertEqual(cs.count_vouchers_bounded(self.fx.company, since, 100), 2)
		self.assertEqual(cs.cancelled_parties(self.fx.company, ple.rows), set())
		# Theirs, read as theirs.
		self.assertEqual(
			[r["name"] for r in cs.read_unreconcile(self.other.company, since).rows], [unreconcile.name]
		)
		self.assertEqual([r["name"] for r in cs.read_ral(self.other.company, since).rows], [ral.name])
		for sql, _values in self.statements:
			# A child-table read goes by parents that this same read already filtered by company.
			self.assertTrue("company" in sql or "parent IN" in sql, sql)


def _fixtures():
	from jarvis.tests.pcal_v2_fixtures import V2Fixtures

	return V2Fixtures("_JPC2_" + uuid4().hex[:10])


class RowKeysCase(TestCase):
	"""F4: the keys of a ledger row are `(str, str)` pairs; a row with no against type or no has no target key."""

	def test_row_keys_take_a_target_only_with_a_type_and_a_no(self):
		from jarvis.payment_calendar.open_index import delta

		for against_type, against_no, target in (
			("Sales Invoice", "SI-1", True),
			(None, "SI-1", False),
			("", "SI-1", False),
			("Sales Invoice", None, False),
			("Sales Invoice", "", False),
			(None, None, False),
		):
			row = {
				"voucher_type": "Payment Entry",
				"voucher_no": "PE-1",
				"against_voucher_type": against_type,
				"against_voucher_no": against_no,
			}
			expected = [("Payment Entry", "PE-1")] + ([("Sales Invoice", "SI-1")] if target else [])
			with self.subTest(against_type=against_type, against_no=against_no):
				self.assertEqual(cs._row_keys(row), expected)
				self.assertEqual(delta._row_keys(row), set(expected))
				sorted(delta._row_keys(row))  # no `TypeError`
