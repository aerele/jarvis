"""F-hr: compare the public Payment Calendar lists with ERPNext reports on test_jarvis."""

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.utils import getdate

from jarvis.payment_calendar import api_v2, pcal_gate
from jarvis.payment_calendar.open_index import purge
from jarvis.payment_calendar.v2 import jobs, open_reads, restricted
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.pcal_v2_api_case import V2ApiCase
from jarvis.tests.pcal_v2_hr_fixtures import (
	advance_settled_claim,
	department,
	employee,
	expense_claim_for,
	gratuity_line,
	payroll_lines,
)
from jarvis.tests.pcal_v2_majors import current_major, major_only
from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time
from jarvis.tests.pcal_v2_report_parity import gate3, gate4, report_details, report_rows, report_totals
from jarvis.tests.pcal_v2_restricted_fixtures import RestrictedFixtures
from jarvis.tests.test_pcal_v2_index_oracle import OracleBase, _first_fill

BUCKETS = ("overdue", "this_month", "after_this_month", "no_due_date")


class TestHRMSReportParity(OracleBase, V2ApiCase, TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.open_company("hr", RestrictedFixtures)
		cls.addClassCleanup(purge.purge_redis, cls.company)
		cls.created = []
		cls.users = []
		cls.changed_permissions = set()
		cls.addClassCleanup(cls.clean_permissions)
		cls.seed()
		frappe.db.commit()
		_first_fill(cls.company)

	@classmethod
	def actor(cls, *roles):
		user = cls.fx.mask_user(*roles)
		cls.users.append(user)
		return user

	@classmethod
	def seed(cls):
		fx = cls.fx
		cls.departments = [department(fx, suffix) for suffix in ("DepartmentA", "DepartmentB")]
		cls.created.extend(("Department", name) for name in cls.departments)
		cls.accountant = cls.actor("Accounts User")
		cls.supplier_actor = cls.actor("Accounts User")
		fx.permit(cls.supplier_actor, "Supplier", fx.supplier)
		cls.employee_actor = cls.actor("Accounts User")
		cls.hr_actor = cls.actor("Accounts User", "HR User")
		fx.permit(cls.hr_actor, "Department", cls.departments[0])
		cls.owner_actor = cls.invoice_actor(owner_only=True)
		cls.invoice_twin = cls.invoice_actor(owner_only=False)

		local = employee(fx, department=cls.departments[0], user_id=cls.employee_actor)
		other = employee(fx, department=cls.departments[1])
		cls.local_claim = expense_claim_for(fx, local, 100).name
		cls.other_claim = expense_claim_for(fx, other, 110).name
		cls.part_paid = expense_claim_for(fx, local, 90).name
		fx.voucher_lines(
			"Payment Entry",
			fx.prefix + "PartPayment",
			[
				{
					"suffix": "PartialPaymentLine",
					"amount": -30,
					"party_type": "Employee",
					"party": local,
					"against_voucher_type": "Expense Claim",
					"against_voucher_no": cls.part_paid,
				}
			],
		)
		cls.advanced, _ = advance_settled_claim(fx, local)
		cls.gratuity = gratuity_line(fx, local)
		cls.payroll = payroll_lines(fx) if current_major() == "16" else None
		cls.types = {"Expense Claim", "Gratuity"}
		if cls.payroll:
			cls.types.add("Payroll Entry")

	@classmethod
	def invoice_actor(cls, *, owner_only):
		role = cls.fx._next_name("InvoiceOwner" if owner_only else "InvoiceReader")
		frappe.get_doc(doctype="Role", role_name=role).insert(ignore_permissions=True)
		cls.created.append(("Role", role))
		doctypes = (
			"Sales Invoice",
			"Purchase Invoice",
			"Payment Entry",
			"Journal Entry",
			"Payment Ledger Entry",
			"Company",
			"Account",
			"Employee",
			"Customer",
			"Supplier",
		)
		if current_major() == "15":
			# Frappe v15 has no Desk User select on Currency, and the report checks it.
			doctypes += ("Currency",)
		for doctype in doctypes:
			before = set(frappe.get_all("Custom DocPerm", filters={"parent": doctype}, pluck="name"))
			frappe.permissions.setup_custom_perms(doctype)
			invoice = doctype in ("Sales Invoice", "Purchase Invoice")
			owner = owner_only and invoice
			frappe.get_doc(
				doctype="Custom DocPerm",
				parent=doctype,
				role=role,
				permlevel=0,
				read=int(doctype != "Employee"),
				select=int(not owner),
				report=int(invoice and not owner),
				if_owner=int(owner),
			).insert(ignore_permissions=True)
			if owner:
				# Frappe requires an unconditional Report grant and a basic permission on its rule.
				frappe.get_doc(
					doctype="Custom DocPerm",
					parent=doctype,
					role=role,
					permlevel=0,
					read=0,
					select=1,
					report=1,
				).insert(ignore_permissions=True)
			after = set(frappe.get_all("Custom DocPerm", filters={"parent": doctype}, pluck="name"))
			cls.created.extend(("Custom DocPerm", name) for name in after - before)
			cls.changed_permissions.add(doctype)
			frappe.clear_cache(doctype=doctype)
		for name in ("Accounts Payable", "Accounts Receivable"):
			cls.add_report_role(name, role)
		user = cls.actor(role)
		cls.fx.permit(user, "Company", cls.company)
		return user

	@classmethod
	def add_report_role(cls, report, role):
		parent = frappe.db.get_value("Custom Role", {"report": report}, "name")
		if parent:
			doc = frappe.get_doc(
				doctype="Has Role",
				parent=parent,
				parenttype="Custom Role",
				parentfield="roles",
				role=role,
			)
			doc.db_insert()
			cls.created.append(("Has Role", doc.name))
		else:
			roles = [{"role": row.role} for row in frappe.get_doc("Report", report).roles]
			doc = frappe.get_doc(doctype="Custom Role", report=report, roles=[*roles, {"role": role}])
			doc.insert(ignore_permissions=True)
			cls.created.append(("Custom Role", doc.name))
			cls.created.extend(("Has Role", row.name) for row in doc.roles)
		frappe.clear_document_cache("Report", report)

	@classmethod
	def clean_permissions(cls):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		for user in cls.users:
			restricted.purge_user(user)
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)
		for doctype, name in reversed(cls.created):
			frappe.db.delete(doctype, {"name": name})
		for doctype in cls.changed_permissions:
			frappe.clear_cache(doctype=doctype)
		for name in ("Accounts Payable", "Accounts Receivable"):
			frappe.clear_document_cache("Report", name)
		frappe.db.commit()

	def actual(self, actor, side):
		frappe.set_user(actor)
		totals = defaultdict(Decimal)
		placement = defaultdict(set)
		selections = [("open_bucket", {"bucket": bucket}) for bucket in BUCKETS] + [("adjustments", {})]
		for kind, options in selections:
			cursor = None
			while True:
				page = self.page(kind, side.lower(), cursor, options)
				if actor != self.owner_actor:
					self.assertNotEqual(page["access"][side.lower()]["status"], "partial")
				for row in page["rows"]:
					if side == "Receivable":
						self.assertNotEqual(row["party_type"], "Employee")
						self.assertNotEqual(row["voucher_type"], "Expense Claim")
					if row["voucher_type"] in self.types:
						key = tuple(
							row[field] for field in ("voucher_type", "voucher_no", "party_type", "party")
						)
						totals[key] += Decimal(row["company"]["outstanding"])
						placement[key].add(
							(
								options.get("bucket", "adjustments"),
								row["posting_date"],
								row["due_date"],
								(row["party_currency"] or {}).get("currency"),
							)
						)
				cursor = page["next_cursor"]
				if not cursor:
					break
		return dict(totals), dict(placement)

	def assert_parity(self, actor, side, totals, report):
		actual_totals, placement = self.actual(actor, side)
		self.assertEqual(actual_totals, totals)
		for key in totals:
			self.assertEqual(placement[key], {self.report_placement(row) for row in report[key]}, key)

	def report_placement(self, row):
		posting = getdate(row["posting_date"])
		# ERPNext uses posting date for ageing when the report has no due date.
		due = getdate(row["due_date"]) if row.get("due_date") else posting
		today = getdate(self.fx.today)
		if due < today:
			bucket = "overdue"
		elif (due.year, due.month) == (today.year, today.month):
			bucket = "this_month"
		else:
			bucket = "after_this_month"
		return bucket, posting.isoformat(), due.isoformat(), row["currency"]

	def page(self, kind, side, cursor, options):
		for _ in range(3):
			self.enqueue.reset_mock()
			with patch_local("request_cache", defaultdict(dict)):
				response = api_v2.get_list(self.company, kind, side, cursor=cursor, **options)
			self.assertTrue(response["ok"], response)
			page = response["data"]
			if page["state"] == "ready":
				return page
			self.assertEqual(page["state"], "calculating", page)
			[admission] = [
				item for item in self.enqueue.call_args_list if item.args[0] == jobs.RESTRICTED_METHOD
			]
			kw = admission.kwargs
			with patch_local("request_cache", defaultdict(dict)):
				restricted.run(*(kw[name] for name in ("user", "company", "op", "args", "key")))
		self.fail(f"{kind} on {side} never became ready")

	def test_accounts_and_employee_actors_match_raw_reports(self):
		all_names = {self.local_claim, self.other_claim, self.part_paid, self.advanced, self.gratuity}
		if self.payroll:
			all_names.add(self.payroll)
		self.addCleanup(frappe.set_user, "Administrator")
		for actor in (self.accountant, self.supplier_actor, self.employee_actor):
			for side in ("Payable", "Receivable"):
				with self.subTest(actor=actor, side=side):
					details = report_details(actor, side, self.company, self.fx.today, self.types)
					raw = report_totals(details)
					if side == "Payable":
						names = all_names - {self.other_claim} if actor == self.employee_actor else all_names
						self.assertEqual({key[1] for key in raw}, names)
						amounts = {key[1]: value for key, value in raw.items()}
						self.assertEqual((amounts[self.part_paid], amounts[self.advanced]), (60, 100))
					else:
						self.assertFalse(raw)
					self.assertEqual(gate4(actor, raw), raw)
					self.assert_parity(actor, side, raw, details)
					if side == "Payable":
						[gratuity] = [
							row for key, rows in details.items() if key[1] == self.gratuity for row in rows
						]
						self.assertFalse(gratuity.get("due_date"))

	def test_hr_reader_is_limited_by_the_document_list(self):
		self.addCleanup(frappe.set_user, "Administrator")
		actor = self.hr_actor
		for side in ("Payable", "Receivable"):
			with self.subTest(side=side):
				details = report_details(actor, side, self.company, self.fx.today, self.types)
				raw = report_totals(details)
				document_rows = gate3(actor, raw)
				expected = gate4(actor, document_rows)
				if side == "Payable":
					self.assertIn(self.other_claim, {key[1] for key in raw})
					self.assertEqual(
						{key[1] for key in document_rows if key[0] == "Expense Claim"},
						{self.local_claim, self.part_paid, self.advanced},
					)
					self.assertLess(document_rows.keys(), raw.keys())
					self.assertIn(self.gratuity, {key[1] for key in expected})
				self.assertEqual(expected, document_rows)
				self.assert_parity(actor, side, expected, details)

	def test_owner_only_invoice_actor_has_no_ledger_types(self):
		self.addCleanup(frappe.set_user, "Administrator")
		admin_rows = report_rows("Administrator", "Payable", self.company, self.fx.today, self.types)
		self.assertTrue(admin_rows)
		twin_report = report_details(self.invoice_twin, "Payable", self.company, self.fx.today, self.types)
		self.assertEqual(report_totals(twin_report), admin_rows)
		self.assert_parity(self.invoice_twin, "Payable", admin_rows, twin_report)
		actor = self.owner_actor
		frappe.set_user(actor)
		gate = pcal_gate.entry(self.company)
		self.assertEqual(set(gate.allowed_sides), {"Payable", "Receivable"})
		self.assertEqual(gate.ledger_types, frozenset())
		self.assertEqual(gate.ledger_guard, "ref_owner_only")
		for side in ("Payable", "Receivable"):
			self.assertEqual(report_rows(actor, side, self.company, self.fx.today, self.types), {})
			self.assertEqual(self.actual(actor, side), ({}, {}))


class TestPayrollDueDateLimit(OracleBase, TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if current_major() == "16":
			cls.enterClassContext(freeze_site_time(datetime(2026, 12, 11, 12)))
			cls.open_company("payrolldue")
			cls.addClassCleanup(purge.purge_redis, cls.company)

	@major_only("16", pair="single:Payroll Entry bank journals group under Payroll Entry on v16")
	def test_payroll_bank_payment_documented_due_date_limit(self):
		posting_date = self.fx.today
		due_date = getdate("2027-01-11")
		payroll = payroll_lines(self.fx, bank_due_date=due_date)
		frappe.db.commit()
		_first_fill(self.company)

		snap = open_reads.snapshot(self.company)
		[calendar_row] = open_reads.open_rows(
			snap, "Payable", "open_bucket", "after_this_month", "asc", 25, None
		)
		self.assertEqual((calendar_row.voucher_type, calendar_row.voucher_no), ("Payroll Entry", payroll))
		self.assertEqual(calendar_row.posting_date, posting_date)
		self.assertEqual(calendar_row.due_date, due_date)
		self.assertEqual(calendar_row.open_company, Decimal(600))

		details = report_details("Administrator", "Payable", self.company, posting_date, {"Payroll Entry"})
		[report_row] = details["Payroll Entry", payroll, "Supplier", self.fx.supplier]
		self.assertEqual(getdate(report_row["posting_date"]), posting_date)
		self.assertFalse(report_row.get("due_date"))
		self.assertEqual(report_row["age"], 0)
		self.assertEqual(report_row["range0"], 0)
		self.assertEqual(Decimal(str(report_row["range1"])), calendar_row.open_company)
		self.assertEqual(Decimal(str(report_row["outstanding"])), calendar_row.open_company)
