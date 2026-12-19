# PLAN-QUESTION: If the other side cannot be counted within the remaining budget,
# leave its count unknown. A hidden or forbidden other side never blocks this list.

import json
import re
import sqlite3
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, call, patch
from uuid import uuid4

import frappe
from erpnext.stock.doctype.item import item
from pymysql.cursors import SSDictCursor

from jarvis.payment_calendar import api_v2, pcal_gate
from jarvis.payment_calendar.open_index import metrics, state, writer
from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM, DOCTYPE_STATE, SIDES
from jarvis.payment_calendar.open_index.keys import company_prefix
from jarvis.payment_calendar.v2 import (
	constants,
	cursor,
	due_book,
	errors,
	formats,
	key_lists,
	key_records,
	lists,
	masks,
	month_book,
	open_reads,
	restricted,
	snapshot,
	sql_hints,
)
from jarvis.payment_calendar.v2.args import validate
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.payment_calendar.v2.updating import UpdatingSet
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_api_case import V2ApiCase
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_list_fixtures import ListFixtures
from jarvis.tests.pcal_v2_open_fixtures import BUILD, CLOCK, TODAY, freeze_site_time

D = Decimal
DAY = TODAY.isoformat()
RECEIVABLE, PAYABLE = SIDES


class TestListRouting(V2ApiCase, TestCase):
	def setUp(self):
		super().setUp()
		self.company = f"_JPC2_{uuid4().hex[:10]}"
		self.gate = pcal_gate.Gate(
			self.company, frappe.session.user, dict.fromkeys(SIDES, pcal_gate.OPEN), {}, False
		)
		self.enterContext(patch.object(api_v2, "refresh_actor_access"))
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.enterContext(patch.object(metrics, "metrics_line"))
		self.enterContext(patch.object(pcal_gate, "entry", return_value=self.gate))
		self.allowed = self.enterContext(patch.object(pcal_gate, "unrestricted", return_value=(True, [])))
		self.stamp = self.enterContext(patch.object(snapshot, "stamp", return_value=(1, BUILD, CLOCK)))
		self.snap = SimpleNamespace(company=self.company, build_version=BUILD, state=None, today=TODAY)
		self.read = self.enterContext(patch.object(open_reads, "snapshot", return_value=self.snap))
		self.db = self.enterContext(patch.object(frappe, "db", Mock()))

	def test_restricted_user_routed_before_list_sql(self):
		self.allowed.return_value = False, ["drift"]
		with patch.object(restricted, "answer", return_value={"state": "calculating"}) as answer:
			result = api_v2.get_list(self.company, "day", "receivable", "due", DAY)
		self.assertEqual(result["data"]["state"], "calculating")
		answer.assert_called_once_with(
			self.gate,
			"get_list",
			validate("get_list", company=self.company, kind="day", side="receivable", view="due", date=DAY),
		)
		self.read.assert_not_called()
		self.db.sql.assert_not_called()

	def test_flip_reroutes_before_list_sql(self):
		self.stamp.side_effect = [(1, BUILD, CLOCK), *[(2, BUILD + 1, CLOCK)] * 3]
		self.allowed.side_effect = [(True, []), (False, ["drift"])]
		with patch.object(restricted, "answer", return_value={"state": "calculating"}) as answer:
			self.assertTrue(api_v2.get_list(self.company, "day", "receivable", "due", DAY)["ok"])
		self.assertEqual(
			self.allowed.call_args_list, [call(self.company, BUILD), call(self.company, BUILD + 1)]
		)
		answer.assert_called_once()
		self.read.assert_not_called()
		self.db.sql.assert_not_called()

	def test_forbidden_side_refused(self):
		self.gate.status[PAYABLE] = pcal_gate.FORBIDDEN
		result = api_v2.get_list(self.company, "day", "payable", "due", DAY)
		self.assertEqual(result["code"], "side_forbidden")
		self.db.sql.assert_not_called()


class TestListSource(TestCase):
	def test_capacity_fallback_keeps_a_masked_date_retryable(self):
		args = validate("get_list", company="Company", kind="adjustments", side="receivable")
		read = lists._ListRead(args, SimpleNamespace(today=TODAY, company=args.company, open_state="ready"))
		totals = SimpleNamespace(voucher_types={"Journal Entry"})
		with self.assertRaises(TemporarilyUnavailable):
			lists._capacity_page(read, {"posting_basis": ["Journal Entry"]}, totals)

	def test_list_source_runs_on_given_connection(self):
		query = "SELECT CAST(%s AS CHAR) AS total"
		source = lists.ListSource(query, ("1.20",), "open", "SELECT DISTINCT voucher_type FROM rows")
		conn = MagicMock()
		stream = conn.cursor.return_value.__enter__.return_value
		stream.fetchmany.side_effect = [[{"total": "1.20"}], []]
		with patch.object(frappe, "db", Mock()) as db:
			db.sql.return_value = [{"total": "1.20"}, {"total": "2.30"}]
			self.assertEqual(list(source.execute(conn, 1)), [[{"total": "1.20"}]])
			db.sql.assert_not_called()
			conn.cursor.assert_called_once_with(SSDictCursor)
			stream.execute.assert_called_once_with(query, ("1.20",))
			self.assertEqual(stream.fetchmany.call_args_list, [call(1), call(1)])
			stream.fetchall.assert_not_called()
			self.assertEqual(list(source.execute(db, 1)), [[{"total": "1.20"}], [{"total": "2.30"}]])
			db.sql.assert_called_once()
			db.unbuffered_cursor.assert_not_called()


class TestPartySort(TestCase):
	def setUp(self):
		self.company = "Company"
		self.gate = pcal_gate.Gate(
			self.company, "reader", {RECEIVABLE: "ok", PAYABLE: "forbidden"}, {}, False
		)
		self.snap = SimpleNamespace(
			company=self.company, today=TODAY, state=None, open_state="ready", build_version=BUILD
		)
		self.db = sqlite3.connect(":memory:")
		self.db.row_factory = sqlite3.Row
		self.addCleanup(self.db.close)
		self.db.execute(f"CREATE TABLE items ({', '.join(lists._COLUMNS)}, selected)")
		self.master_mask = (pcal_gate.MaskedField("Supplier", "supplier_name", "Supplier", "Supplier Name"),)
		self.enterContext(patch_local("session", frappe._dict(user=self.gate.actor)))
		self.enterContext(patch_local("pcal_indexed_master_masks", {}))
		self.enterContext(patch.object(frappe, "db", Mock(get_value=Mock(return_value="USD"))))
		self.enterContext(patch.object(formats, "share_precision", return_value=2))
		self.enterContext(patch.object(lists, "now_datetime", return_value=CLOCK))
		self.enterContext(patch.object(cursor.secret, "derive", return_value=b"party-sort-test"))
		self.enterContext(patch.object(lists, "_over_budget", return_value=False))
		self.enterContext(patch.object(lists._ListRead, "examined_bound", return_value=2))
		self.enterContext(
			patch.object(
				lists._ListRead,
				"query",
				return_value=("SELECT * FROM items WHERE selected", {"undated": "1900-01-01"}),
			)
		)
		self.enterContext(patch.object(lists, "_rows_for_keys", side_effect=self.rows_for_keys))
		self.enterContext(patch.object(month_book, "_select", side_effect=self.select))
		self.enterContext(patch.object(lists.overview, "read_access", side_effect=self.read_access))
		self.enterContext(patch.object(lists.overview, "read_candidates", return_value={}))
		self.enterContext(
			patch.object(pcal_gate, "_read_indexed_master_masks", side_effect=self.indexed_masks)
		)
		self.permission = self.enterContext(patch.object(pcal_gate, "party_master_masks", return_value=()))
		self.add_party("Customer", "Visible")

	def test_party_sort_refuses_every_page_with_a_masked_foreign_master(self):
		self.add_party("Supplier", "!Foreign")
		requests = []
		for order in ("asc", "desc"):
			first = self.read(order=order, page_size=1)
			self.assertIsNotNone(first["next_cursor"])
			requests.extend(
				(order, size, token) for size, token in ((1, None), (1, first["next_cursor"]), (2, None))
			)
		self.permission.return_value = self.master_mask
		for order, size, token in requests:
			with self.subTest(order=order, page_size=size, last_page=token is not None):
				self.assert_party_sort_masked(order=order, cursor=token, page_size=size)

	def test_party_sort_ignores_masked_foreign_rows_outside_the_filter(self):
		self.add_party("Supplier", "!Foreign", selected=False)
		self.add_party("Customer", "A customer")
		self.permission.return_value = self.master_mask
		data = self.read()
		self.assertEqual(data["sort"], "party")
		self.assertEqual([row["party"] for row in data["rows"]], ["A customer", "Visible"])

	def test_party_sort_refuses_a_foreign_row_added_after_the_mask_cache_read(self):
		self.permission.return_value = self.master_mask
		self.assertEqual(pcal_gate.indexed_master_masks(self.company, RECEIVABLE, BUILD), ())
		self.add_party("Supplier", "!Foreign")
		self.assertEqual(pcal_gate.indexed_master_masks(self.company, RECEIVABLE, BUILD), ())
		self.assert_party_sort_masked(order="desc", page_size=1)
		data = self.read(sort="date", page_size=2)
		self.assertEqual(data["sort"], "date")
		self.assertEqual(data["total"], 2)
		self.assertIsNone(next(row for row in data["rows"] if row["party_type"] == "Supplier")["party"])

	def test_party_sort_refuses_when_the_full_order_cannot_be_checked(self):
		self.add_party("Supplier", "!Foreign")
		self.permission.return_value = self.master_mask
		with patch.object(constants, "DIRECT_LIST_MAX", 1):
			self.assert_party_sort_masked(page_size=1)

	def test_posting_party_sort_uses_key_list_when_over_direct_limit(self):
		self.add_party("Customer", "Another customer")
		self.db.execute("UPDATE items SET voucher_type = 'Sales Invoice'")
		self.add_party("Supplier", "!Foreign", selected=False)
		self.permission.return_value = self.master_mask
		for over_budget in (False, True):
			with (
				self.subTest(over_budget=over_budget),
				patch.object(constants, "DIRECT_LIST_MAX", 1),
				patch.object(lists, "_over_budget", return_value=over_budget),
				patch.object(lists, "_key_list_page", return_value=lists._Page()) as key_list,
			):
				data = self.read(kind="day", view="posting", date=DAY)
				self.assertEqual(data["sort"], "party")
				self.assertEqual(key_list.call_args.args[1:], ("party", "asc"))

	def test_masked_date_and_outstanding_sorts_return_a_page(self):
		self.permission.return_value = self.master_mask
		# The mask cache was read before the foreign row arrived.
		self.assertEqual(pcal_gate.indexed_master_masks(self.company, RECEIVABLE, BUILD), ())
		self.add_party("Supplier", "!Foreign")
		selection = {"kind": "day", "view": "due", "date": DAY, "page_size": 1}
		hidden = {"outstanding": ["Journal Entry"], "posting_basis": ["Journal Entry"]}
		candidates = {"receivable": {"el_placement": []}}
		access = self.read_access(self.gate, BUILD)
		access["receivable"]["hidden"] = hidden

		with (
			patch.object(lists.overview, "read_access", return_value=access),
			patch.object(lists.overview, "read_candidates", return_value=candidates),
			patch.object(lists._ListRead, "window", object()),
			patch.object(
				restricted._RestrictedRead, "book_state", return_value=lists.states.StateInfo("ready")
			),
			patch.object(restricted, "_open_snapshot", return_value=self.snap),
			patch.object(restricted, "_sales_scope", return_value=(None, False)),
			patch.object(
				restricted, "visible_rows", side_effect=lambda _, side, rows, scope, **kw: (rows, False)
			),
		):
			for sort in ("outstanding", "date"):
				with self.subTest(sort=sort):
					args = self.args(sort=sort, **selection)
					read = self.restricted_read()
					read.access = access
					read.candidates = candidates
					result, records = read.build_list(args)
					result["stamp"] = [BUILD]
					selected = key_records.page(
						1, args.page_size, 2, lambda start, end: records[start : end + 1]
					)
					with patch.object(restricted, "_page_keys", return_value=selected):
						delivered = restricted._deliver_list(
							self.gate, args, TODAY, "key", b"", result, [BUILD], False
						)
					for data in (delivered, self.read(sort=sort, **selection)):
						self.assertEqual((data["sort"], data["order"]), ("voucher", "asc"))
						self.assertEqual(data["total"], 2)
						self.assertEqual([row["voucher_no"] for row in data["rows"]], ["!Foreign"])
						self.assertIsNone(data["rows"][0]["party"])

	def test_restricted_build_refuses_before_ordering_and_packing_keys(self):
		self.add_party("Supplier", "!Foreign")
		self.permission.return_value = self.master_mask
		read = self.restricted_read()
		with (
			patch.object(restricted, "_ordered_keys") as order,
			self.assertRaises(errors.PartySortMasked),
		):
			read.build_list(self.args())
		order.assert_not_called()

	def test_restricted_result_without_party_types_queues_a_rebuild(self):
		args = self.args()
		result, _ = self.restricted_read().build_list(args)
		result.pop("party_types")
		self.permission.return_value = self.master_mask
		self.assert_restricted_result_queues(args, result, [BUILD, 0, "", "", 0], [BUILD, 0, "", "", 0])

	def test_restricted_party_sort_queues_a_rebuild_after_a_delta(self):
		self.permission.return_value = self.master_mask
		requests = [self.args(order=order) for order in ("asc", "desc")]
		cached = [self.restricted_read().build_list(args)[0] for args in requests]
		self.add_party("Supplier", "!Foreign")
		for args, result in zip(requests, cached, strict=True):
			with self.subTest(order=args.order):
				self.assert_restricted_result_queues(
					args, result, [BUILD, 0, "", "", 0], [BUILD, 0, CLOCK.isoformat(), "", 0]
				)
				with self.assertRaises(errors.PartySortMasked):
					self.restricted_read().build_list(args)

	def assert_restricted_result_queues(self, args, result, stored, current):
		raw = json.dumps({**result, "stamp": stored}).encode()
		with (
			patch.object(frappe, "cache", Mock(get=Mock(return_value=raw))),
			patch.object(restricted, "_data_stamp", return_value=current),
			patch.object(restricted, "_admit") as admit,
			patch.object(restricted, "_pending_payload", return_value={"state": "calculating"}),
			patch.object(restricted, "_page_keys") as page_keys,
		):
			data = restricted._answer(self.gate, "get_list", args, TODAY, "key")
		self.assertEqual(data["state"], "calculating")
		admit.assert_called_once_with(self.gate, "get_list", args, "key")
		page_keys.assert_not_called()

	def assert_party_sort_masked(self, **kwargs):
		with self.assertRaises(errors.PartySortMasked) as failure:
			self.read(**kwargs)
		self.assertEqual(
			errors.envelope(failure.exception),
			{"ok": False, "state": "invalid", "code": "party_sort_masked", "retryable": False},
		)

	def read(self, **kwargs):
		return lists._read_list(self.gate, self.args(**kwargs), self.snap)

	def args(self, **kwargs):
		return validate(
			"get_list",
			company=self.company,
			side="receivable",
			**{"kind": "overdue_and_today", "sort": "party", **kwargs},
		)

	def restricted_read(self):
		read = restricted._RestrictedRead.__new__(restricted._RestrictedRead)
		read.gate = self.gate
		read.snap = self.snap
		read.candidates = {}
		read.access = self.read_access(self.gate, BUILD)
		read.head = Mock(return_value={"state": "ready", "access": read.access})
		read.list_rows = lambda _: map(
			frappe._dict, self.select("SELECT * FROM items WHERE selected", {}, as_dict=True)
		)
		return read

	def add_party(self, master, party, *, selected=True):
		self.db.execute(
			"INSERT INTO items (row_id, row_kind, voucher_type, voucher_no, party_type, party, party_name, term_idx, selected) "
			"VALUES (?, 'due', 'Journal Entry', ?, ?, ?, ?, 1, ?)",
			(party, party, master, party, party, selected),
		)

	def select(self, sql, params, *, as_dict):
		return [dict(row) for row in self.db.execute(re.sub(r"%\((\w+)\)s", r":\1", sql), params)]

	def rows_for_keys(self, read, selected, *, allow_missing=False):
		rows = self.select(*read.query(), as_dict=True)
		by_key = {key_records.row_key(row): row for row in rows}
		return [by_key[key] for key in selected]

	def read_access(self, gate, version):
		fields = pcal_gate.indexed_master_masks(gate.company, RECEIVABLE, version)
		return {
			"receivable": {
				"status": "ok",
				"masked": masks.field_payload(fields),
				"hidden": {"party": ["Journal Entry"]} if fields else {},
			}
		}

	def indexed_masks(self, company, side, build, conn):
		if self.db.execute("SELECT 1 FROM items WHERE party_type = 'Supplier'").fetchone():
			return self.permission.return_value
		return ()


class TestListLedger(V2ApiCase, TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()
		cls.enterClassContext(freeze_site_time(CLOCK, lists, restricted, state, writer, item))
		cls.addClassCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		cls.fx = ListFixtures(f"_JPC2_{uuid4().hex[:10]}")
		cls.company = cls.fx.company
		cls.addClassCleanup(cls.fx.clean_lists)
		cls.fx.open_build()
		frappe.db.set_value(DOCTYPE_STATE, cls.company, {"last_delta_at": CLOCK, "last_reconcile_at": CLOCK})
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		self.addCleanup(self.assert_user_restored)
		self.addCleanup(self.fx.clean_case)
		self.addCleanup(self.clear_list_budget_memos)
		for module in (formats, sql_hints, snapshot):
			module.clear()
			self.addCleanup(module.clear)
		self.gate = pcal_gate.Gate(
			self.company, frappe.session.user, dict.fromkeys(SIDES, pcal_gate.OPEN), {}, False
		)
		self.enterContext(patch.object(api_v2, "refresh_actor_access"))
		self.enterContext(patch.object(metrics, "flush_alerts"))
		self.enterContext(patch.object(frappe, "enqueue"))
		self.enterContext(patch.object(pcal_gate, "entry", return_value=self.gate))
		self.enterContext(patch.object(pcal_gate, "unrestricted", return_value=(True, [])))
		self.pending = self.enterContext(
			patch("jarvis.payment_calendar.v2.updating.resolved", return_value=self.updating())
		)

	def test_fixture_imports_resolve(self):
		self.assertIsInstance(self.fx, V2Fixtures)

	def test_day_list_equals_day_figures(self):
		invoice = self.fx.invoice(amount=D("125.50"))
		day = str(invoice.payment_schedule[0].due_date)
		snap = open_reads.snapshot(self.company)
		start = frappe.utils.getdate(day)
		end = start + timedelta(days=1)
		window = due_book.window_for(snap.state, RECEIVABLE, snap)
		expected = due_book.due_days(self.company, RECEIVABLE, start, end, window, snap.state)[start]
		data = self.data(kind="day", view="due", date=day)
		self.assertEqual(data["total"], expected.count)
		self.assertEqual(D(data["list_total"]["net"]), expected.net)
		self.assertEqual(D(data["list_total"]["tax"]), expected.grand - expected.net)
		self.assertEqual(D(data["list_total"]["total"]), expected.total)

	def test_bucket_list_equals_bucket(self):
		self.fx.seed_due("overdue", due_date=TODAY - timedelta(days=1), open_company=D("37.25"))
		self.fx.seed_due("today")
		snap = open_reads.snapshot(self.company)
		expected = open_reads.overview(snap)[RECEIVABLE].buckets["overdue"]
		data = self.data(kind="open_bucket", bucket="overdue")
		self.assertEqual(expected.count, 1)
		self.assertEqual(data["total"], expected.count)
		self.assertEqual(D(data["list_total"]["outstanding"]), expected.amount)

	def test_overdue_list_equals_card(self):
		old = self.fx.seed_due("overdue", due_date=TODAY - timedelta(days=1))
		today = self.fx.seed_due("today", open_company=D("15.25"))
		self.fx.seed_due("tomorrow", due_date=TODAY + timedelta(days=1))
		updating = self.fx.seed_due("updating")
		self.pending.return_value = self.updating((updating["voucher_type"], updating["voucher_no"]))
		snap = open_reads.snapshot(self.company)
		figures = open_reads.overview(snap)[RECEIVABLE]
		data = self.data(kind="overdue_and_today")
		self.assertEqual(figures.overdue + figures.due_today, D("115.25"))
		self.assertEqual(D(data["list_total"]["outstanding"]), figures.overdue + figures.due_today)
		self.assertEqual(
			{row["voucher_no"] for row in data["rows"]}, {old["voucher_no"], today["voucher_no"]}
		)

	def test_adjustments_total_net_tax_null(self):
		self.fx.seed_due(
			"adjustment",
			kind="adjustment",
			adjustment_kind="advance",
			due_date=None,
			amount_company=D("-50"),
			open_company=D("-30"),
		)
		data = self.data(kind="adjustments")
		self.assertEqual(
			data["list_total"], {"net": None, "tax": None, "total": "-50.00", "outstanding": "-30.00"}
		)
		row = data["rows"][0]
		self.assertEqual(row["adjustment_kind"], "advance")
		self.assertIsNone(row["company"]["net"])
		self.assertIsNone(row["company"]["tax"])

	def test_party_currency_usd_eur_on_inr(self):
		self.fx.foreign_invoice("USD", 80)
		self.fx.foreign_invoice("EUR", 90)
		data = self.posted()
		self.assertEqual(data["currency"], "INR")
		self.assertEqual(set(data["formats"]), {"USD", "EUR"})
		self.assertEqual({row["party_currency"]["total"] for row in data["rows"]}, {"100.00"})
		self.assertEqual(data["list_total"]["total"], "17000.00")

	def test_usd_invoice_on_inr_account_shows_inr(self):
		self.fx.invoice(terms=0, currency="USD", conversion_rate=80)
		data = self.posted()
		row = data["rows"][0]
		self.assertEqual(row["party_currency"]["currency"], "INR")
		self.assertEqual(row["party_currency"]["total"], row["company"]["total"])
		self.assertEqual(data["formats"], {})

	def test_revaluation_je_party_currency_adjustment(self):
		item = self.fx.seed_due(
			"revaluation",
			kind="adjustment",
			adjustment_kind="exchange_adjustment",
			due_date=None,
			amount_company=D("500"),
			open_company=D("500"),
			account_currency="USD",
			amount_account=D("0"),
			open_account=D("0"),
		)
		row = self.data(kind="adjustments")["rows"][0]
		self.assertEqual(row["voucher_no"], item["voucher_no"])
		self.assertEqual(row["voucher_type"], "Journal Entry")
		self.assertEqual(row["adjustment_kind"], "exchange_adjustment")
		self.assertEqual(row["company"]["total"], "500.00")
		self.assertEqual(row["party_currency"]["total"], "0.00")
		self.assertEqual(row["party_currency"]["currency"], "USD")

	def test_je_due_usd_account(self):
		self.fx.seed_due("usd-je", account_currency="USD", amount_account=D("3.20"), open_account=D("2.50"))
		row = self.data(kind="day", view="due", date=DAY)["rows"][0]
		self.assertEqual(row["voucher_type"], "Journal Entry")
		self.assertEqual(
			row["party_currency"],
			{
				"currency": "USD",
				"net": "3.20",
				"tax": "0.00",
				"rounding": "0.00",
				"total": "3.20",
				"outstanding": "2.50",
			},
		)

	def test_sort_outstanding_abs_updating_last(self):
		items = [
			self.fx.seed_due(label, open_company=amount)
			for label, amount in (("plus", D("30")), ("minus", D("-50")), ("updating", D("70")))
		]
		self.pending.return_value = self.updating((items[2]["voucher_type"], items[2]["voucher_no"]))
		rows = self.data(kind="day", view="due", date=DAY)["rows"]
		self.assertEqual([row["voucher_no"] for row in rows], [items[i]["voucher_no"] for i in (1, 0, 2)])
		self.assertTrue(rows[-1]["updating"])
		self.assertIsNone(rows[-1]["company"]["outstanding"])

	def test_sort_fallback_echoed(self):
		self.fx.invoice(terms=0)
		with self.fx.hidden(RECEIVABLE, {"outstanding": ["Sales Invoice"]}):
			data = self.posted()
		self.assertEqual((data["sort"], data["order"]), ("date", "asc"))
		self.assertIsNone(data["rows"][0]["company"]["outstanding"])
		self.assertIsNone(data["list_total"]["outstanding"])

	def test_tiebreaks_stable_pages(self):
		invoice = self.fx.invoice()
		for term in invoice.payment_schedule:
			frappe.db.set_value("Payment Schedule", term.name, "due_date", TODAY, update_modified=False)
		first = self.data(kind="day", view="due", date=DAY, page_size=1)
		second = self.data(kind="day", view="due", date=DAY, page_size=1, cursor=first["next_cursor"])
		self.assertEqual([page["rows"][0]["term"]["idx"] for page in (first, second)], [1, 2])
		self.assertEqual(first["list_total"], second["list_total"])
		back = self.data(kind="day", view="due", date=DAY, page_size=1, cursor=second["prev_cursor"])
		self.assertEqual(back["rows"], first["rows"])

	def test_insert_between_pages_without_delta_cursor_stale(self):
		self.fx.invoice(terms=0)
		self.fx.invoice(terms=0)
		first = self.posted(page_size=1)
		self.fx.invoice(terms=0)
		result = self.request(kind="day", view="posting", date=DAY, page_size=1, cursor=first["next_cursor"])
		self.assertEqual(result["code"], "cursor_stale")

	def test_payment_between_pages_open_list_cursor_stale(self):
		invoice = self.fx.invoice(terms=0)
		item = self.fx.seed_due(
			"invoice", voucher_type=invoice.doctype, voucher_no=invoice.name, kind="term", term_idx=0
		)
		self.fx.seed_due("other")
		first = self.data(kind="overdue_and_today", page_size=1)
		self.fx.payment_entry(invoice)
		self.pending.return_value = self.updating((item["voucher_type"], item["voucher_no"]))
		result = self.request(kind="overdue_and_today", page_size=1, cursor=first["next_cursor"])
		self.assertEqual(result["code"], "cursor_stale")

	def test_date_keyset_large_open_list_no_repeat_no_skip(self):
		items = [self.fx.seed_due(label) for label in ("a", "b", "c")]
		names = [item["voucher_no"] for item in items]
		with patch.object(constants, "DIRECT_LIST_MAX", 1):
			first = self.data(kind="overdue_and_today", sort="date", page_size=1)
			self.fx.seed_due("0")
			second = self.data(
				kind="overdue_and_today", sort="date", page_size=1, cursor=first["next_cursor"]
			)
			third = self.data(
				kind="overdue_and_today", sort="date", page_size=1, cursor=second["next_cursor"]
			)
			back = self.data(kind="overdue_and_today", sort="date", page_size=1, cursor=third["prev_cursor"])
		self.assertEqual([page["rows"][0]["voucher_no"] for page in (first, second, third)], names)
		self.assertEqual(back["rows"], second["rows"])

	def test_keyset_keeps_next_cursor_after_earlier_rows_leave(self):
		items = [self.fx.seed_due(label) for label in "abcdef"]
		with patch.object(constants, "DIRECT_LIST_MAX", 1):
			data = self.data(kind="overdue_and_today", sort="date", page_size=1)
			for _ in range(2):
				data = self.data(
					kind="overdue_and_today", sort="date", page_size=1, cursor=data["next_cursor"]
				)
			self.pending.return_value = self.updating(
				*((item["voucher_type"], item["voucher_no"]) for item in items[:3])
			)
			data = self.data(kind="overdue_and_today", sort="date", page_size=1, cursor=data["next_cursor"])
			self.assertEqual(data["rows"][0]["voucher_no"], items[3]["voucher_no"])
			self.assertIsNotNone(data["next_cursor"])
			data = self.data(kind="overdue_and_today", sort="date", page_size=1, cursor=data["next_cursor"])
			self.assertEqual(data["rows"][0]["voucher_no"], items[4]["voucher_no"])

	def test_keyset_cursor_survives_delta(self):
		self.fx.seed_due("a")
		self.fx.seed_due("b")
		with patch.object(constants, "DIRECT_LIST_MAX", 1):
			first = self.data(kind="overdue_and_today", sort="date", page_size=1)
			frappe.db.set_value(DOCTYPE_STATE, self.company, "last_delta_at", CLOCK + timedelta(seconds=1))
			second = self.data(
				kind="overdue_and_today", sort="date", page_size=1, cursor=first["next_cursor"]
			)
		self.assertEqual(second["page"], 2)

	def test_large_list_never_built_in_request(self):
		with (
			patch.object(month_book, "examined_bound", return_value=constants.SYNC_ROWS_MAX + 1),
			patch.object(key_lists, "lookup", return_value=None) as lookup,
			patch.object(key_lists, "build") as build,
		):
			data = self.posted(sort="date", page_size=2)
		self.assertEqual(data["state"], "calculating")
		self.assertIsNone(data["rows"])
		lookup.assert_called_once()
		binding, sort = lookup.call_args.args
		selection = validate(
			"get_list",
			company=self.company,
			kind="day",
			side="receivable",
			view="posting",
			date=DAY,
			sort="date",
		)
		self.assertEqual(binding.args, replace(selection, page_size=None))
		self.assertEqual(sort, "date")
		self.assertRegex(binding.digest, r"^[0-9a-f]{64}$")
		build.assert_not_called()

	def test_open_list_bound_routes_to_job_without_totals(self):
		self.fx.seed_due("a")
		self.fx.seed_due("b")
		with (
			patch.object(constants, "SYNC_ROWS_MAX", 1),
			patch.object(lists, "_totals", wraps=lists._totals) as totals,
		):
			self.assertEqual(self.data(kind="overdue_and_today")["state"], "calculating")
		totals.assert_not_called()

	def test_list_aggregate_timeout_is_memoized_for_polls(self):
		error = frappe.db.OperationalError(1969, "test deadline")
		with (
			patch.object(month_book, "examined_bound", return_value=0) as bound,
			patch.object(lists, "_totals", side_effect=error) as totals,
			patch.object(key_lists, "lookup", return_value=None) as lookup,
		):
			for _ in range(2):
				self.assertEqual(self.posted()["state"], "calculating")
		bound.assert_called_once()
		totals.assert_called_once()
		self.assertEqual(lookup.call_count, 2)

	def test_other_side_count_timeout_keeps_selected_page(self):
		invoice = self.fx.invoice(terms=0)
		select = month_book._select

		def read(sql, params, **kwargs):
			if sql.startswith("SELECT COUNT(*) AS count FROM (") and params.get("side") == "Payable":
				raise frappe.db.OperationalError(1969, "test deadline")
			return select(sql, params, **kwargs)

		with patch.object(month_book, "_select", side_effect=read):
			data = self.posted()
		self.assertEqual(data["rows"][0]["voucher_no"], invoice.name)
		self.assertIsNone(data["counts"]["payable"])

	def test_book_list_over_capacity_uses_date_pages_without_enqueuing(self):
		invoices = [self.fx.invoice(terms=0) for _ in range(2)]
		with (
			patch.object(constants, "DIRECT_LIST_MAX", 1),
			patch.object(constants, "KEY_LIST_MAX_BYTES", constants.KEY_RECORD_BYTES),
			patch.object(key_lists, "lookup") as lookup,
		):
			first = self.posted(page_size=1)
			self.assertEqual(first["sort"], "date")
			second = self.posted(page_size=1, cursor=first["next_cursor"])
			previous = self.posted(page_size=1, cursor=second["prev_cursor"])
		self.assertEqual(
			[first["rows"][0]["voucher_no"], second["rows"][0]["voucher_no"]],
			sorted(invoice.name for invoice in invoices),
		)
		self.assertEqual(previous["rows"], first["rows"])
		lookup.assert_not_called()

	def test_capacity_page_timeout_is_retryable(self):
		self.fx.seed_due("a")
		self.fx.seed_due("b")
		with (
			patch.object(constants, "DIRECT_LIST_MAX", 1),
			patch.object(key_lists, "over_capacity", return_value=True),
			patch.object(
				lists, "_keyset_page", side_effect=frappe.db.OperationalError(1969, "test deadline")
			),
		):
			result = self.request(kind="overdue_and_today")
		self.assertEqual(result.get("code"), "temporarily_unavailable")
		self.assertTrue(result["retryable"])

	def test_capacity_marker_without_totals_is_retryable(self):
		with (
			patch.object(lists, "_sync_totals", return_value=(constants.SYNC_ROWS_MAX + 1, None, None, None)),
			patch.object(key_lists, "lookup", return_value=SimpleNamespace(too_large=True, totals=None)),
		):
			result = self.request(kind="overdue_and_today")
		self.assertEqual(result.get("code"), "temporarily_unavailable")
		self.assertTrue(result["retryable"])

	def test_key_list_byte_cap_falls_back_to_date(self):
		self.fx.seed_due("a")
		self.fx.seed_due("b")
		with (
			patch.object(constants, "DIRECT_LIST_MAX", 1),
			patch.object(key_lists, "lookup", return_value=SimpleNamespace(too_large=True)) as lookup,
		):
			data = self.data(kind="overdue_and_today", page_size=1)
		self.assertEqual((data["sort"], data["order"]), ("date", "asc"))
		self.assertIsNotNone(data["next_cursor"])
		self.assertEqual(lookup.call_args.args[1], "outstanding")

	def test_key_list_ready_delivers_rows_by_key(self):
		invoice = self.fx.invoice(terms=0)
		totals = lists.payload.ListTotals(1, D("100"), D("100"), D("100"), D("0"), {invoice.doctype})
		record = SimpleNamespace(stamp="test-stamp", totals=totals, too_large=False)
		with (
			patch.object(month_book, "examined_bound", return_value=constants.SYNC_ROWS_MAX + 1),
			patch.object(key_lists, "lookup", return_value=record),
			patch.object(
				key_lists, "page", return_value=[("invoice", invoice.doctype, invoice.name, 0, "")]
			) as page,
		):
			data = self.posted()
		page.assert_called_once_with(record, 1, 25)
		self.assertEqual(data["rows"][0]["voucher_no"], invoice.name)
		self.assertEqual(data["list_total"]["total"], "100.00")

	def test_k44_never_in_list(self):
		cases = self.fx.k48_invoices()
		data = self.posted()
		vouchers = {row["voucher_no"] for row in data["rows"]}
		self.assertTrue({cases[key].name for key in ("other_company", "null", "empty")} <= vouchers)
		self.assertFalse({cases[key].name for key in ("same_company", "zero", "zero_return")} & vouchers)

	def test_masked_due_refused_any_day(self):
		self.fx.invoice()
		with self.fx.hidden(RECEIVABLE, {"due_basis": ["Sales Invoice"]}):
			result = self.request(kind="day", view="due", date="2026-12-01")
		self.assertEqual(result["code"], "hidden_by_mask")

	def test_counts_other_side_null_never_refuses(self):
		self.fx.invoice(side=PAYABLE)
		with self.fx.hidden(PAYABLE, {"due_basis": ["Purchase Invoice"]}):
			data = self.data(kind="day", view="due", date=DAY)
		self.assertEqual(data["counts"], {"receivable": 0, "payable": None})

	def test_money_cast_char_in_rows(self):
		self.fx.invoice(terms=0)
		request = validate(
			"get_list", company=self.company, kind="day", side="receivable", view="posting", date=DAY
		)
		source = lists.list_source(self.gate, request, open_reads.snapshot(self.company))
		[[row]] = list(source.execute(frappe.db, 1))
		for key in (
			"net",
			"grand",
			"total",
			"party_net",
			"party_grand",
			"party_total",
			"open_company",
			"open_account",
		):
			with self.subTest(key=key):
				self.assertIsInstance(row[key], str)

	def test_stored_payroll_target_type_and_dates(self):
		item = self.fx.seed_due("payroll", voucher_type="Payroll Entry")
		with patch.object(due_book, "window_for", return_value=due_book.Window.EMPTY):
			row = self.data(kind="day", view="due", date=DAY)["rows"][0]
		self.assertEqual(row["voucher_no"], item["voucher_no"])
		self.assertEqual(
			(row["voucher_type"], row["due_date"], row["posting_date"]), ("Payroll Entry", DAY, DAY)
		)

	def posted(self, **kwargs):
		return self.data(kind="day", view="posting", date=DAY, **kwargs)

	def clear_list_budget_memos(self):
		for key in frappe.cache.scan_iter(match=f"{company_prefix(self.company)}:list-over-budget:*"):
			frappe.cache.delete(key)

	def request(self, **kwargs):
		return api_v2.get_list(self.company, **{"side": "receivable", **kwargs})

	def data(self, **kwargs):
		result = self.request(**kwargs)
		self.assertTrue(result["ok"], result.get("code"))
		return result["data"]

	@staticmethod
	def updating(*vouchers):
		return UpdatingSet(frozenset(vouchers), frozenset(), None, False)
