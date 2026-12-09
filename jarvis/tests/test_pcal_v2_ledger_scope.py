"""PR-B lite rule and AR/AP report parity. Run on test_jarvis."""

from collections import defaultdict
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe

from jarvis.payment_calendar import api_v2, pcal_gate
from jarvis.payment_calendar.v2 import jobs, restricted, updating
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_api_case import V2ApiCase
from jarvis.tests.pcal_v2_fixtures import _delete_rows
from jarvis.tests.pcal_v2_open_fixtures import CLOCK, TODAY, freeze_site_time
from jarvis.tests.pcal_v2_restricted_fixtures import RestrictedFixtures
from jarvis.tests.test_pcal_v2_index_oracle import _ar_rows

REFUSED = {"ok": False, "state": "forbidden", "code": "ledger_scope", "retryable": False}
PLE = "Payment Ledger Entry"
BUCKETS = ("overdue", "this_month", "after_this_month", "no_due_date")


class LedgerScopeCase(V2ApiCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		require_calendar_test_site()
		cls.addClassCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		cls.enterClassContext(freeze_site_time(CLOCK, restricted))
		cls.fx = RestrictedFixtures(f"_JPC2_{uuid4().hex[:12]}")
		cls.addClassCleanup(cls.fx.clean_restricted)
		cls.company = cls.fx.company
		cls.fx.restricted_build()
		cls.actors = [cls.fx.mask_user("Accounts User") for _ in range(2)]
		cls.addClassCleanup(cls.delete_actors)
		cls.peer_customer = cls.fx._make_party("Customer", "PeerCustomer")
		cls.peer_supplier = cls.fx._make_party("Supplier", "PeerSupplier")
		cls.peer_center = (
			frappe.get_doc(
				doctype="Cost Center",
				cost_center_name=cls.fx.prefix + "-CostCenter",
				company=cls.company,
				parent_cost_center=frappe.db.get_value(
					"Cost Center", {"company": cls.company, "is_group": 1}, "name"
				),
			)
			.insert()
			.name
		)
		cls.invoice = cls.fx.indexed_invoice("25")
		peer_invoice = cls.fx.indexed_invoice("35", customer=cls.peer_customer)
		frappe.db.set_value(PLE, {"voucher_no": peer_invoice.name}, "cost_center", cls.peer_center)
		cls.ledger = frappe.db.get_value(PLE, {"voucher_no": cls.invoice.name}, "name")
		frappe.db.set_value(PLE, {"voucher_no": cls.invoice.name}, "cost_center", cls.fx.cost_center)
		cls.seed_payable(cls.fx.supplier, cls.fx.cost_center)
		cls.seed_payable(cls.peer_supplier, cls.peer_center)
		frappe.db.commit()

	@classmethod
	def seed_payable(cls, supplier, cost_center):
		from jarvis.payment_calendar.open_index import voucher_build
		from jarvis.payment_calendar.open_index.constants import DOCTYPE_OPEN_ITEM
		from jarvis.tests.pcal_v2_open_fixtures import BUILD

		invoice = cls.fx.invoice(side="Payable", supplier=supplier, terms=0)
		frappe.db.set_value(PLE, {"voucher_no": invoice.name}, "cost_center", cost_center)
		result = voucher_build.build(cls.company, BUILD, [(invoice.doctype, invoice.name)], window={})
		for row in result.items:
			frappe.get_doc(doctype=DOCTYPE_OPEN_ITEM, **row).db_insert()

	@classmethod
	def delete_actors(cls):
		frappe.db.rollback()
		frappe.set_user("Administrator")
		_delete_rows("User", {"name": ("in", cls.actors)})
		frappe.db.commit()
		cls.fx.clear_mask_caches()

	def setUp(self):
		super().setUp()
		self.user, self.other = self.actors
		self.permission_names = []
		self.custom_fields = []
		self.enterContext(patch.object(restricted, "get_job_status", return_value=None))
		self.enterContext(patch.object(jobs, "enqueue_restricted", side_effect=self.run_restricted))
		self.enterContext(patch.object(frappe, "enqueue"))
		self.enterContext(
			patch.object(
				updating, "resolved", return_value=updating.UpdatingSet(frozenset(), frozenset(), None, False)
			)
		)
		self.enterContext(patch_local("request_cache", defaultdict(dict)))

	def tearDown(self):
		try:
			frappe.db.rollback()
			frappe.set_user("Administrator")
			self.clear_permissions()
			for name in self.custom_fields:
				_delete_rows("Custom Field", {"name": name})
			frappe.db.commit()
			if self.custom_fields:
				frappe.clear_cache(doctype=PLE)
		finally:
			frappe.set_user(self._pcal_actor)
			super().tearDown()

	def clear_permissions(self):
		if self.permission_names:
			frappe.db.delete("User Permission", {"name": ("in", self.permission_names)})
			frappe.db.commit()
			self.permission_names.clear()
		for actor in self.actors:
			frappe.cache.hdel("user_permissions", actor)
			frappe.cache.hdel("roles", actor)
			restricted.purge_user(actor)

	def permission(self, allow, value, applicable_for=None, *, user=None, hide_descendants=1):
		# Raw fixture rows also let us exercise custom link and scoped-DocType cases.
		doc = frappe.get_doc(
			doctype="User Permission",
			name=f"{self.fx.prefix}-UP-{uuid4().hex[:12]}",
			user=user or self.user,
			allow=allow,
			for_value=value,
			applicable_for=applicable_for,
			apply_to_all_doctypes=not applicable_for,
			hide_descendants=hide_descendants,
		)
		doc.set_user_and_timestamp()
		doc.db_insert()
		self.permission_names.append(doc.name)
		frappe.cache.hdel("user_permissions", doc.user)
		return doc

	def link_field(self, doctype, *, ignore=0):
		fieldname = f"custom_pcal_lite_{uuid4().hex[:8]}"
		field = frappe.get_doc(
			doctype="Custom Field",
			name=f"{PLE}-{fieldname}",
			dt=PLE,
			fieldname=fieldname,
			label=fieldname,
			fieldtype="Link",
			options=doctype,
			ignore_user_permissions=ignore,
		)
		# The rule reads metadata. Keep the fixture out of the ERPNext table schema.
		field.set_user_and_timestamp()
		field.db_insert()
		self.custom_fields.append(field.name)
		frappe.db.commit()
		frappe.clear_cache(doctype=PLE)
		return fieldname

	def run_restricted(self, user, company, op, args, key, token):
		restricted.run(user, company, op, args, key)
		return True

	def call_as(self, method, *args, **kwargs):
		frappe.db.rollback()
		with self.fx.as_mask_user(self.user), patch_local("request_cache", defaultdict(dict)):
			return method(*args, **kwargs)

	def read_list(self, **selection):
		response = self.call_as(api_v2.get_list, self.company, **selection)
		if response.get("data", {}).get("state") == "calculating":
			response = self.call_as(api_v2.get_list, self.company, **selection)
		self.assertTrue(response["ok"], response)
		return response["data"]

	def personas(self):
		company = ("Company", self.company)
		return (
			("Cost Center", True, [("Cost Center", self.fx.cost_center)]),
			("Project", True, [("Project", self.fx.prefix + "-Project")]),
			("Account", True, [("Account", self.fx.receivable)]),
			("Finance Book", True, [("Finance Book", self.fx.prefix + "-Book")]),
			("Currency", True, [("Currency", "INR")]),
			("DocType", True, [("DocType", "Sales Invoice")]),
			("PLE applicable_for", True, [("Cost Center", self.fx.cost_center, PLE)]),
			("PLE name", True, [(PLE, self.ledger)]),
			("Customer scoped", True, [("Customer", self.fx.customer, "Sales Invoice")]),
			("Supplier scoped", True, [("Supplier", self.fx.supplier, "Purchase Invoice")]),
			("Cost Center unrelated", False, [("Cost Center", self.fx.cost_center, "Sales Invoice")]),
			("Customer", False, [("Customer", self.fx.customer)]),
			(
				"Customer mixed",
				False,
				[("Customer", self.fx.customer), ("Customer", self.peer_customer, "Sales Invoice")],
			),
			("Supplier", False, [("Supplier", self.fx.supplier)]),
			("Company", False, [company]),
			("Unrestricted", False, []),
		)


class TestLedgerScope(LedgerScopeCase, TestCase):
	def test_rule_and_report_parity(self):
		for label, scoped, rows in self.personas():
			with self.subTest(persona=label):
				self.clear_permissions()
				for row in rows:
					self.permission(*row)
				frappe.db.commit()
				self.assertEqual(pcal_gate.ledger_scoped(self.company, self.user), scoped)
				for side in ("Receivable", "Payable"):
					with self.fx.as_mask_user(self.user):
						self.assertTrue(frappe.has_permission(PLE, "read"))
						report = _ar_rows(self.company, side, False, TODAY)
					if scoped:
						self.assertEqual(self.call_as(api_v2.get_context, self.company), REFUSED)
						continue
					vouchers = set()
					for bucket in BUCKETS:
						data = self.read_list(kind="open_bucket", side=side.lower(), bucket=bucket)
						vouchers.update(row["voucher_no"] for row in data["rows"])
					self.assertEqual(vouchers, {row["voucher_no"] for row in report})
					self.assertTrue(report)

	def test_dynamic_dimension_company_link_and_ignore(self):
		self.link_field("Territory", ignore=1)
		self.permission("Territory", self.fx._groups["Territory"])
		self.assertFalse(pcal_gate.ledger_scoped(self.company, self.user))
		self.link_field("Territory")
		self.assertTrue(pcal_gate.ledger_scoped(self.company, self.user))
		self.clear_permissions()
		self.permission("Company", self.company)
		self.assertFalse(pcal_gate.ledger_scoped(self.company, self.user))
		self.assertFalse(pcal_gate.ledger_scoped(None, self.user))
		self.link_field("Company")
		self.assertTrue(pcal_gate.ledger_scoped(self.company, self.user))
		self.assertTrue(pcal_gate.ledger_scoped(None, self.user))

	def test_administrator_and_company_none(self):
		admin = self.permission("Cost Center", self.fx.cost_center, user="Administrator")
		try:
			self.assertFalse(pcal_gate.ledger_scoped(self.company, "Administrator"))
		finally:
			frappe.db.delete("User Permission", {"name": admin.name})
			frappe.cache.hdel("user_permissions", "Administrator")
		self.permission("Company", self.company)
		self.assertFalse(pcal_gate.ledger_scoped(None, self.user))
		self.assertTrue(pcal_gate.ledger_scoped(self.fx.prefix + "-Other", self.user))
		self.permission("Customer", self.fx.customer, "Sales Invoice")
		self.assertTrue(pcal_gate.ledger_scoped(None, self.user))

	def test_company_permission_includes_child_only_when_descendants_are_allowed(self):
		child = self.fx._peer
		self.fx._make_company(child)
		# Use an isolated interval for the two fixture companies. Teardown rolls the changes back.
		frappe.db.set_value("Company", self.company, {"lft": -4, "rgt": -1, "is_group": 1})
		frappe.db.set_value("Company", child, {"lft": -3, "rgt": -2, "parent_company": self.company})
		permission = self.permission("Company", self.company, hide_descendants=0)
		self.assertFalse(pcal_gate.ledger_scoped(child, self.user))
		frappe.db.set_value("User Permission", permission.name, "hide_descendants", 1)
		self.assertTrue(pcal_gate.ledger_scoped(child, self.user))
