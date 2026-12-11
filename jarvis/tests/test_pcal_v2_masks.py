# PLAN-QUESTION: The frozen signatures leave candidate source names, the side refusal signal,
# and the sort date basis open. Use the names below, None for a forbidden side, and consider
# both date masks unless the caller scopes them to the list's date field. If no sort is
# allowed, return a retryable error.
# PLAN-QUESTION: The due source lists an invoice doctype in the plan. Contract 4.2 requires
# an actual candidate row, so require a qualifying invoice before adding that doctype.

"""R1b-AC10, the masks and membership rules of contract sections 4.2 and 4.3."""

import csv
from datetime import date, datetime, time
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe

from jarvis.payment_calendar import pcal_gate
from jarvis.payment_calendar.open_index import metrics
from jarvis.payment_calendar.v2 import csv_writer, masks
from jarvis.payment_calendar.v2.errors import HiddenByMask, SideForbidden, TemporarilyUnavailable
from jarvis.tests.pcal_v2_majors import current_major

RECEIVABLE = "Receivable"
PAYABLE = "Payable"
SI = "Sales Invoice"
PI = "Purchase Invoice"
JE = "Journal Entry"
PE = "Payment Entry"
PAYROLL = "Payroll Entry"
PS = "Payment Schedule"
TODAY = date(2026, 12, 6)
SORTS = ("outstanding", "date", "party", "voucher")


def _gate(*voucher_doctypes, company="_JPC2_Masks"):
	return pcal_gate.Gate(
		company=company,
		actor="Administrator",
		status={RECEIVABLE: "ok", PAYABLE: "ok"},
		masked={},
		sales_person_rowgate=False,
		voucher_doctypes=voucher_doctypes,
	)


def _candidate_sets(*, due=(), posting=(), open_types=(), el_placement=()):
	return {
		"due": frozenset(due),
		"posting": frozenset(posting),
		"open": frozenset(open_types),
		"el_placement": frozenset(el_placement),
	}


class TestFixtureImports(TestCase):
	def test_fixture_imports_resolve(self):
		from jarvis.tests.pcal_v2_fixtures import V2Fixtures
		from jarvis.tests.pcal_v2_mask_fixtures import MaskFixtures

		self.assertTrue(issubclass(MaskFixtures, V2Fixtures))


class TestMaskRules(TestCase):
	def test_index_candidates_reuse_only_the_same_writer_stamp(self):
		from datetime import datetime

		from jarvis.payment_calendar.v2 import snapshot

		cache = {}
		stamp = (1, 2, datetime(2026, 12, 6))
		with (
			patch.object(
				snapshot, "stamp", side_effect=[stamp, stamp, stamp, (2, *stamp[1:]), (2, *stamp[1:])]
			),
			patch.object(frappe.cache, "get", side_effect=cache.get),
			patch.object(
				frappe.cache, "set", side_effect=lambda key, value, **kw: cache.update({key: value})
			),
			patch.object(frappe.db, "sql_list", side_effect=[[JE], [PE]]) as query,
		):
			self.assertEqual(masks._index_types("Co", RECEIVABLE, "open", 2), {JE})
			self.assertEqual(masks._index_types("Co", RECEIVABLE, "open", 2), {JE})
			self.assertEqual(masks._index_types("Co", RECEIVABLE, "open", 2), {PE})
		self.assertEqual(query.call_count, 2)

	def test_je_posting_date_hides_only_je_rows(self):
		hidden = self.hidden(JE, "posting_date")
		self.assertEqual(hidden, {"posting_basis": [JE]})
		for doctype in (SI, PE, JE):
			with self.subTest(doctype=doctype):
				self.assertEqual(doctype in hidden["posting_basis"], doctype == JE)

	def test_je_posting_basis_nulls_due_view_when_je_due_exists(self):
		hidden = self.hidden(JE, "posting_date")
		candidates = _candidate_sets(due=(PI, JE), posting=(PI,), open_types=(PI, JE), el_placement=(JE,))
		self.assertTrue(masks.set_is_null(hidden, "due", candidates))
		self.assertTrue(masks.set_is_null(hidden, "dated_open", candidates))
		self.assertFalse(masks.set_is_null(hidden, "posting", candidates))
		self.assertFalse(masks.set_is_null(hidden, "adjustments", candidates))
		self.assertFalse(masks.set_is_null(hidden, "calendar_open", candidates))

	def test_je_adjustment_only_does_not_null_cards(self):
		hidden = self.hidden(JE, "posting_date")
		candidates = _candidate_sets(due=(PI,), posting=(PI,), open_types=(PI, JE))
		for set_name in ("dated_open", "due", "posting", "adjustments", "calendar_open"):
			with self.subTest(set_name=set_name):
				self.assertFalse(masks.set_is_null(hidden, set_name, candidates))
		masks.refuse("overdue_and_today", None, PAYABLE, hidden, candidates)

	def test_is_return_brings_outstanding(self):
		hidden = self.hidden(PI, "is_return")
		self.assertEqual(hidden, {"is_return": [PI], "outstanding": [PI]})
		candidates = _candidate_sets(due=(PI,), posting=(PI,), open_types=(PI,))
		for set_name in ("dated_open", "open", "adjustments", "calendar_open"):
			with self.subTest(set_name=set_name):
				self.assertTrue(masks.set_is_null(hidden, set_name, candidates))
		self.assertFalse(masks.set_is_null(hidden, "due", candidates))
		self.assertFalse(masks.set_is_null(hidden, "posting", candidates))

	def test_return_against_hides_outstanding(self):
		self.assertEqual(self.hidden(PI, "return_against"), {"outstanding": [PI]})

	def test_candidates_after_row_gates(self):
		gate = _gate(JE)
		rows = (
			{
				"voucher_type": JE,
				"voucher_no": "excluded",
				"kind": "due",
				"due_date": TODAY,
				"posting_date": TODAY,
			},
			{
				"voucher_type": PE,
				"voucher_no": "visible",
				"kind": "due",
				"due_date": TODAY,
				"posting_date": TODAY,
			},
		)
		with (
			patch.object(frappe, "session", SimpleNamespace(user=gate.actor)),
			patch.object(pcal_gate, "unrestricted", return_value=(False, ["sales_person_rowgate"])),
			patch.object(masks, "_read_candidates") as read,
		):
			with self.assertRaises(TemporarilyUnavailable):
				masks.candidates(gate.company, RECEIVABLE, "el_placement", 4, gate)
			# B13 supplies the rows after the voucher, party and Sales Person checks.
			visible = (row for row in rows if row["voucher_no"] == "visible")
			source = masks.VisibleRows("el_placement", visible)
			candidates = masks.candidates(gate.company, RECEIVABLE, source, 4, gate)
			read.assert_not_called()
		self.assertEqual(candidates, frozenset({PE}))
		self.assertFalse(
			masks.set_is_null(
				self.hidden(JE, "posting_date"), "due", _candidate_sets(el_placement=candidates)
			)
		)

	def test_refusal_table_each_row(self):
		open_kinds = (("overdue_and_today", None), ("open_bucket", None))
		due_kinds = (("day", "due"), ("month", "due"))
		posting_kinds = (("day", "posting"), ("month", "posting"))
		all_kinds = (*open_kinds, *due_kinds, *posting_kinds, ("adjustments", None))
		candidates = _candidate_sets(due=(PI, JE), posting=(PI,), open_types=(PI, JE), el_placement=(JE,))
		cases = (
			(None, all_kinds, SideForbidden),
			({"due_basis": [PI]}, (*open_kinds, *due_kinds), HiddenByMask),
			({"posting_basis": [PI]}, posting_kinds, HiddenByMask),
			({"posting_basis": [JE]}, due_kinds, HiddenByMask),
			({"posting_basis": [JE]}, open_kinds, HiddenByMask),
			({"outstanding": [PI]}, (*open_kinds, ("adjustments", None)), HiddenByMask),
		)
		for index, (hidden, affected, error) in enumerate(cases, 1):
			for kind, view in affected:
				with self.subTest(rule=index, kind=kind, view=view), self.assertRaises(error):
					masks.refuse(kind, view, PAYABLE, hidden, candidates)
		for kind, view in all_kinds:
			with self.subTest(kind=kind, view=view):
				masks.refuse(kind, view, PAYABLE, {"due_basis": [SI], "outstanding": [SI]}, candidates)

	def test_sort_fallback_never_reads_hidden(self):
		hidden = {"outstanding": [PI], "due_basis": [PI], "party": [PI]}
		cases = (
			("outstanding", "asc", hidden, "ready", SORTS, ("voucher", "asc")),
			("date", "desc", {}, "ready", ("outstanding", "party", "voucher"), ("outstanding", "desc")),
			("outstanding", "desc", {}, "preparing", SORTS, ("date", "asc")),
			("party", "desc", {}, "ready", SORTS, ("party", "desc")),
			("date", "desc", {"due_basis": [JE]}, "ready", SORTS, ("date", "desc")),
		)
		for sort, order, masked, open_state, allowed, expected in cases:
			with self.subTest(sort=sort, masked=masked, open_state=open_state, allowed=allowed):
				self.assertEqual(
					masks.effective_sort(sort, order, masked, {PI}, open_state, allowed), expected
				)
		with self.assertRaises(TemporarilyUnavailable):
			masks.effective_sort("date", "desc", hidden, {PI}, "ready", ("date",))

	def test_party_currency_mask_empties_formats(self):
		for fieldname in ("currency", "party_account_currency"):
			with self.subTest(fieldname=fieldname):
				hidden = self.hidden(PI, fieldname)
				self.assertEqual(hidden, {"party_currency": [PI]})
				for row_types, expected in (({PI}, True), ({JE}, False), (set(), False)):
					self.assertEqual(masks.set_is_null(hidden, "party_currency", row_types), expected)

	def test_value_id_aggregate_rule(self):
		hidden = self.hidden(PI, "base_net_total")
		whole_due_book = _candidate_sets(due=(PI, JE))
		self.assertFalse(masks.set_is_null(hidden, "due", whole_due_book))
		for row_types, expected in (({PI, JE}, True), ({JE}, False), (set(), False)):
			with self.subTest(row_types=row_types):
				self.assertEqual(masks.set_is_null(hidden, "net", row_types), expected)

	def test_party_master_mask_hides_party_on_every_voucher_type(self):
		gate = _gate(PAYROLL, PI)
		field = pcal_gate.MaskedField("Customer", "customer_name", "Customer", "Customer Name")
		with patch.object(pcal_gate, "masked_fields", return_value=[field]):
			hidden = masks.hidden_map(gate, RECEIVABLE, gate.voucher_doctypes)
		self.assertEqual(hidden, {"party": sorted((SI, JE, PE, PAYROLL))})
		for doctype in hidden["party"]:
			with self.subTest(doctype=doctype):
				self.assertEqual(
					masks.effective_sort("party", "desc", hidden, {doctype}, "ready", SORTS),
					("outstanding", "desc"),
				)
				masked = masks.set_is_null(hidden, "party", {doctype})
				row = {"voucher_type": doctype, "party_name": None if masked else "Fixture", "company": {}}
				cells = csv_writer.row_cells(row, "due", "company", 2)
				with patch.object(csv_writer, "_", side_effect=str):
					line = csv_writer.encode([cells]).decode("utf-8-sig")
				self.assertEqual(next(csv.reader([line]))[3], "")

	def test_el_doctype_mask_uses_build_voucher_types(self):
		gate = _gate(PAYROLL)
		field = pcal_gate.MaskedField(PAYROLL, "posting_date", PAYROLL, "Posting Date")
		with patch.object(pcal_gate, "masked_fields", return_value=[field]) as masked_fields:
			self.assertEqual(
				masks.hidden_map(gate, PAYABLE, gate.voucher_doctypes), {"posting_basis": [PAYROLL]}
			)
		masked_fields.assert_called_once_with(PAYABLE, voucher_doctypes=(PAYROLL,), indexed_masks=())

	def hidden(self, doctype, fieldname):
		field = pcal_gate.MaskedField(doctype, fieldname, doctype, fieldname)
		gate = _gate()
		with patch.object(pcal_gate, "masked_fields", return_value=[field]):
			return masks.hidden_map(gate, PAYABLE, gate.voucher_doctypes)


class TestMaskFixtures(TestCase):
	@classmethod
	def setUpClass(cls):
		from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
		from jarvis.tests.pcal_v2_mask_fixtures import MaskFixtures
		from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time

		require_calendar_test_site()
		cls.enterClassContext(freeze_site_time(datetime.combine(TODAY, time.min)))
		original_user = frappe.session.user
		cls.addClassCleanup(frappe.set_user, original_user)
		frappe.set_user("Administrator")
		frappe.db.savepoint("pcal_v2_mask_company")
		cls.addClassCleanup(frappe.db.value_cache.clear)
		cls.addClassCleanup(frappe.db.rollback, save_point="pcal_v2_mask_company")
		cls.fx = MaskFixtures("_JPC2_" + uuid4().hex[:10])

	def setUp(self):
		metrics._reset_queue()
		self.addCleanup(metrics._reset_queue)
		frappe.db.savepoint("pcal_v2_masks")
		self.addCleanup(self.clean_fixture)

	def clean_fixture(self):
		frappe.db.rollback(save_point="pcal_v2_masks")
		frappe.db.value_cache.clear()
		self.fx.clear_mask_caches()

	def test_ps_due_date_listed_under_invoice(self):
		self.fx.hide_field(PS, "due_date", native=current_major() == "16")
		gate = _gate()
		user = self.fx.mask_user()
		with self.fx.as_mask_user(user):
			payload = masks.masked_payload(gate, PAYABLE, gate.voucher_doctypes)
			self.assertIn({"doctype": PS, "fieldname": "due_date", "label": "Due Date"}, payload)
			self.assertEqual(masks.hidden_map(gate, PAYABLE, gate.voucher_doctypes)["due_basis"], [PI])
		self.assertEqual(frappe.session.user, "Administrator")

	def test_select_only_user_ps_fields_masked_never_zero(self):
		user = self.fx.select_only_user()
		gate = _gate()
		with self.fx.as_mask_user(user):
			self.assertTrue(frappe.only_has_select_perm(SI))
			self.assertFalse(frappe.has_permission(SI, "read", ignore_share_permissions=True))
			fields = pcal_gate.mask_list(RECEIVABLE)
			present = {field.fieldname for field in fields if field.doctype == PS}
			payload = masks.masked_payload(gate, RECEIVABLE, gate.voucher_doctypes)
			masked = {field["fieldname"] for field in payload if field["doctype"] == PS}
			self.assertTrue(present)
			self.assertEqual(masked, present)
			hidden = masks.hidden_map(gate, RECEIVABLE, gate.voucher_doctypes)
			self.assertEqual(hidden["due_basis"], [SI])
			self.assertTrue(masks.set_is_null(hidden, "due", _candidate_sets(due=(SI,))))
		self.assertEqual(frappe.session.user, "Administrator")

	def test_payroll_target_candidate_from_stored_open_item(self):
		payroll = self.fx.payroll_target()
		self.assertFalse(frappe.db.exists("Payment Ledger Entry", {"voucher_no": payroll.target.name}))
		doctype = PAYROLL if current_major() == "16" else JE
		due_rows = [row for row in payroll.items if row["kind"] == "due"]
		(row,) = due_rows
		self.assertEqual(row["voucher_type"], doctype)
		self.assertEqual(row["posting_date"], TODAY)
		self.assertEqual(row["due_date"], TODAY)
		if current_major() == "16":
			self.assertEqual(row["voucher_no"], payroll.target.name)
			self.assertEqual(row["open_company"], Decimal("600"))
		else:
			self.assertEqual(row["voucher_no"], payroll.accrual.name)
		gate = _gate(doctype, company=self.fx.company)
		with (
			patch.object(pcal_gate, "unrestricted", return_value=(True, [])),
			patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql,
		):
			types = masks.candidates(self.fx.company, PAYABLE, "open", payroll.build, gate)
			placed = masks.candidates(self.fx.company, PAYABLE, "el_placement", payroll.build, gate)
			other_side = masks.candidates(self.fx.company, RECEIVABLE, "open", payroll.build, gate)
			other_build = masks.candidates(self.fx.company, PAYABLE, "open", payroll.build + 1, gate)
		self.assertEqual(types, frozenset({doctype}))
		self.assertEqual(placed, frozenset({doctype}))
		self.assertFalse(other_side)
		self.assertFalse(other_build)
		self.assertTrue(sql.called)
		for call in sql.call_args_list:
			self.assertNotIn("Payment Ledger Entry", str(call.args[0]))
		self.fx.hide_field(doctype, "posting_date")
		roles = ("Accounts User", "HR Manager") if doctype == PAYROLL else ("Accounts User",)
		user = self.fx.mask_user(*roles)
		with self.fx.as_mask_user(user):
			hidden = masks.hidden_map(gate, PAYABLE, gate.voucher_doctypes)
			self.assertIn(doctype, hidden["posting_basis"])
			self.assertTrue(masks.set_is_null(hidden, "due", _candidate_sets(el_placement=placed)))
		self.assertEqual(frappe.session.user, "Administrator")
