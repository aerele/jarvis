"""R1a-AC40: the Payment Calendar v2 entry gate and the per-doctype masks (plan T4, design 5, O30-1).

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_gate_entry
"""

from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import api_v2, pcal_gate
from jarvis.payment_calendar.pcal_gate import MaskedField
from jarvis.tests.payment_calendar_fixtures import CalendarFixtures, require_calendar_test_site
from jarvis.tests.pcal_v2_majors import major_only

SAVEPOINT = "pcal_gate_entry"
PAYMENT_SCHEDULE = "Payment Schedule"

# The design's mask list (design 5, P-1, P-2a, U-27, contract 4.2): the fields of both sides, then the party fields.
INVOICE_FIELDS = {
	"base_net_total",
	"base_total_taxes_and_charges",
	"base_grand_total",
	"base_rounded_total",
	"base_rounding_adjustment",
	"net_total",
	"total_taxes_and_charges",
	"grand_total",
	"rounded_total",
	"rounding_adjustment",
	"outstanding_amount",
	"currency",
	"party_account_currency",
	"is_return",
	"return_against",
	"is_opening",
	"due_date",
	"posting_date",
}
SCHEDULE_FIELDS = {
	"due_date",
	"invoice_portion",
	"payment_amount",
	"base_payment_amount",
	"paid_amount",
	"discounted_amount",
	"outstanding",
	"base_outstanding",
}
VOUCHER_FIELDS = {
	"Payment Entry": {"posting_date", "party", "party_type", "is_opening"},
	"Journal Entry": {"posting_date", "due_date", "is_opening"},
}
SIDE_DESIGN = {
	"Receivable": ("Sales Invoice", {"customer", "customer_name"}, "Customer", {"customer_name"}),
	"Payable": ("Purchase Invoice", {"supplier", "supplier_name"}, "Supplier", {"supplier_name"}),
}


class GateCase(TestCase):
	def setUp(self):
		require_calendar_test_site()
		frappe.set_user("Administrator")
		frappe.db.savepoint(SAVEPOINT)
		self.fx = CalendarFixtures()

	def tearDown(self):
		frappe.set_user("Administrator")
		# Restore the report flags and other fixture changes.
		frappe.db.rollback(save_point=SAVEPOINT)
		for doctype in (
			"Sales Invoice",
			"Purchase Invoice",
			"Journal Entry",
			"Payment Entry",
			"Payment Schedule",
		):
			frappe.clear_cache(doctype=doctype)
		frappe.clear_document_cache("Report", "Accounts Payable")
		frappe.clear_document_cache("Report", "Accounts Receivable")

	def user(self, jarvis=True):
		user = self.fx.user()
		if jarvis:
			frappe.get_doc("User", user).add_roles("Jarvis User")
		frappe.clear_cache(user=user)
		return user

	def as_user(self, **kwargs):
		user = self.user(**kwargs)
		frappe.set_user(user)
		return user

	def set_field_property(self, doctype, fieldname, prop, value, property_type="Check"):
		"""Write a Property Setter as Administrator, then give the caller's user back (BN-28)."""
		user = frappe.session.user
		frappe.set_user("Administrator")
		try:
			frappe.get_doc(
				{
					"doctype": "Property Setter",
					"doctype_or_field": "DocField",
					"doc_type": doctype,
					"field_name": fieldname,
					"property": prop,
					"property_type": property_type,
					"value": str(value),
				}
			).insert(ignore_permissions=True)
			frappe.clear_cache(doctype=doctype)
		finally:
			frappe.set_user(user)

	def hide_by_permlevel(self, doctype, fieldname):
		"""Both majors: a field at permlevel 2 is hidden. No standard role of the invoices reads level 2
		(Accounts Manager and All read level 1)."""
		self.set_field_property(doctype, fieldname, "permlevel", 2, "Int")

	def masked(self, side):
		return pcal_gate.masked_fields(side)

	def keys(self, masked):
		return {(m.doctype, m.fieldname) for m in masked}


class TestEntryGate(GateCase):
	def test_disabled_user_refused(self):
		user = self.as_user()
		frappe.db.set_value("User", user, "enabled", 0, update_modified=False)
		with self.assertRaises(frappe.PermissionError):
			pcal_gate.entry(self.fx.company)

	def test_website_user_refused(self):
		user = self.as_user()
		frappe.db.set_value("User", user, "user_type", "Website User", update_modified=False)
		with self.assertRaises(frappe.PermissionError):
			pcal_gate.entry(self.fx.company)

	def test_no_jarvis_access_refused(self):
		self.as_user(jarvis=False)
		with self.assertRaises(frappe.PermissionError):
			pcal_gate.entry(self.fx.company)

	def test_company_not_permitted_refused(self):
		user = self.user()
		other = CalendarFixtures()
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Company", "for_value": other.company}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		with self.assertRaises(frappe.PermissionError):
			pcal_gate.entry(self.fx.company)

	def test_unknown_company_refused(self):
		self.as_user()
		with self.assertRaises(frappe.DoesNotExistError):
			pcal_gate.entry("_JPC2_ no such company")

	def test_both_sides_open_for_a_finance_user(self):
		self.as_user()
		gate = pcal_gate.entry(self.fx.company)
		self.assertEqual(gate.status, {"Receivable": "ok", "Payable": "ok"})
		self.assertEqual(gate.company, self.fx.company)
		self.assertFalse(gate.sales_person_rowgate)

	def test_ap_without_report_side_forbidden(self):
		self.forbid_report("Accounts Payable")
		self.as_user()
		gate = pcal_gate.entry(self.fx.company)
		self.assertEqual(gate.status, {"Receivable": "ok", "Payable": "forbidden"})
		self.assertEqual(gate.masked["Payable"], ())
		self.assertEqual(gate.allowed_sides, ("Receivable",))

	def test_disabled_payable_report_leaves_receivable_open(self):
		self.assert_disabled_report_closes_one_side("Accounts Payable", "payable", "receivable")

	def test_disabled_receivable_report_leaves_payable_open(self):
		self.assert_disabled_report_closes_one_side("Accounts Receivable", "receivable", "payable")

	def test_missing_report_only_forbids_its_side_in_context(self):
		frappe.db.delete("Report", {"name": "Accounts Payable"})
		frappe.clear_document_cache("Report", "Accounts Payable")
		self.as_user()
		with patch.object(frappe.db, "rollback"):
			result = api_v2.get_context(self.fx.company)
		self.assertTrue(result["ok"], result)
		self.assertEqual(result["data"]["access"]["payable"]["status"], "forbidden")
		self.assertEqual(result["data"]["access"]["receivable"]["status"], "ok")

	def test_missing_index_state_table_is_temporarily_unavailable(self):
		self.as_user()
		missing_table = frappe.db.ProgrammingError(1146, "Index State table does not exist")
		with (
			patch.object(pcal_gate.state, "get", side_effect=missing_table) as read,
			patch.object(frappe.db, "rollback") as rollback,
			patch.object(api_v2, "_log_internal_error") as log,
		):
			result = api_v2.get_context(self.fx.company)
		read.assert_called_once_with(self.fx.company)
		rollback.assert_called_once_with()
		log.assert_not_called()
		self.assertEqual(result["code"], "temporarily_unavailable")
		self.assertTrue(result["retryable"])

	def test_both_forbidden_permission_error(self):
		self.forbid_report("Accounts Payable")
		self.forbid_report("Accounts Receivable")
		self.as_user()
		with self.assertRaises(frappe.PermissionError):
			pcal_gate.entry(self.fx.company)

	def test_sales_person_rowgate_both_majors(self):
		user = self.user()
		sales_person = self.fx.insert(
			"Sales Person", "SP", sales_person_name=self.fx.prefix + "SP", parent_sales_person="Sales Team"
		)
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Sales Person", "for_value": sales_person}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		gate = pcal_gate.entry(self.fx.company)
		# never a refusal: the Receivable side stays open and carries the row gate
		self.assertEqual(gate.status["Receivable"], "ok")
		self.assertTrue(gate.sales_person_rowgate)

	def forbid_report(self, report):
		"""A Custom Role replaces the roles of a report; a role the test user lacks closes it to the user."""
		frappe.set_user("Administrator")
		frappe.get_doc(
			{"doctype": "Custom Role", "report": report, "roles": [{"role": "System Manager"}]}
		).insert(ignore_permissions=True)
		frappe.clear_document_cache("Report", report)
		frappe.clear_cache()

	def assert_disabled_report_closes_one_side(self, report, closed, opened):
		frappe.db.set_value("Report", report, "disabled", 1, update_modified=False)
		frappe.clear_document_cache("Report", report)
		self.as_user()
		# Keep the fixture savepoint if the API returns an error.
		with patch.object(frappe.db, "rollback"):
			result = api_v2.get_context(self.fx.company)
		self.assertTrue(result["ok"], result)
		data = result["data"]
		self.assertEqual(data["access"][closed], {"status": "forbidden", "masked": [], "hidden": {}})
		self.assertEqual(data["access"][opened]["status"], "ok")
		self.assertFalse(data["can_export"][closed])


class TestMasks(GateCase):
	@major_only("16", pair="single:v15 has no native masks")
	def test_masked_base_net_total_on_si_only(self):
		self.as_user()
		self.set_field_property("Sales Invoice", "base_net_total", "mask", 1)
		receivable = self.keys(self.masked("Receivable"))
		payable = self.keys(self.masked("Payable"))
		self.assertEqual(receivable, {("Sales Invoice", "base_net_total")})
		self.assertEqual(payable, set())

	def test_je_posting_date_masked_hides_only_je(self):
		self.as_user()
		self.hide_by_permlevel("Journal Entry", "posting_date")
		for side in ("Receivable", "Payable"):
			self.assertEqual(self.keys(self.masked(side)), {("Journal Entry", "posting_date")})
		masked = self.masked("Receivable")
		self.assertEqual(
			pcal_gate.by_voucher_doctype(masked),
			{"Journal Entry": frozenset({("Journal Entry", "posting_date")})},
		)

	def test_payment_schedule_mask_grouped_under_invoice(self):
		self.as_user()
		self.hide_by_permlevel("Payment Schedule", "due_date")
		receivable = pcal_gate.by_voucher_doctype(self.masked("Receivable"))
		payable = pcal_gate.by_voucher_doctype(self.masked("Payable"))
		self.assertEqual(receivable, {"Sales Invoice": frozenset({("Payment Schedule", "due_date")})})
		self.assertEqual(payable, {"Purchase Invoice": frozenset({("Payment Schedule", "due_date")})})

	def test_si_and_ps_due_date_distinct_in_masked(self):
		self.as_user()
		self.hide_by_permlevel("Sales Invoice", "due_date")
		self.hide_by_permlevel("Payment Schedule", "due_date")
		masked = self.masked("Receivable")
		due = [m for m in masked if m.fieldname == "due_date"]
		self.assertEqual(len(due), 2)
		self.assertEqual(
			{(m.doctype, m.parent_doctype) for m in due},
			{("Sales Invoice", "Sales Invoice"), ("Payment Schedule", "Sales Invoice")},
		)
		grouped = pcal_gate.by_voucher_doctype(masked)
		self.assertEqual(
			grouped,
			{"Sales Invoice": frozenset({("Sales Invoice", "due_date"), ("Payment Schedule", "due_date")})},
		)

	def test_permlevel_field_hidden(self):
		self.as_user()
		self.hide_by_permlevel("Purchase Invoice", "outstanding_amount")
		self.assertEqual(self.keys(self.masked("Payable")), {("Purchase Invoice", "outstanding_amount")})
		self.assertEqual(self.masked("Receivable"), [])

	def test_permlevel_read_makes_the_field_visible(self):
		user = self.user()
		self.hide_by_permlevel("Purchase Invoice", "outstanding_amount")
		frappe.set_user("Administrator")
		# A Custom DocPerm replaces the standard rows of the doctype: keep the level-0 read of the role.
		for permlevel in (0, 2):
			frappe.get_doc(
				{
					"doctype": "Custom DocPerm",
					"parent": "Purchase Invoice",
					"role": "Accounts Manager",
					"permlevel": permlevel,
					"read": 1,
				}
			).insert(ignore_permissions=True)
		frappe.clear_cache(doctype="Purchase Invoice")
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		self.assertEqual(self.masked("Payable"), [])

	def test_child_field_follows_the_permlevels_of_its_parent(self):
		# Payment Schedule has no permission rows of its own: level 1 is read through the parent invoice.
		# Accounts Manager reads level 1 of a Purchase Invoice, Accounts User does not.
		self.set_field_property(PAYMENT_SCHEDULE, "due_date", "permlevel", 1, "Int")
		self.as_user()
		self.assertEqual(self.masked("Payable"), [])
		frappe.set_user("Administrator")
		user = self.fx.user(role="Accounts User")
		frappe.get_doc("User", user).add_roles("Jarvis User")
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		self.assertEqual(self.keys(self.masked("Payable")), {(PAYMENT_SCHEDULE, "due_date")})
		self.assertEqual(self.masked("Receivable"), [])  # Sales Invoice level 1 is open to role All

	def test_unreadable_schedule_table_field_hides_every_schedule_field(self):
		"""CDX-1: Frappe drops the whole `payment_schedule` table when the parent's table field is unreadable."""
		self.as_user()
		schedule = {
			(PAYMENT_SCHEDULE, m.fieldname)
			for m in pcal_gate.mask_list("Receivable")
			if m.doctype == PAYMENT_SCHEDULE
		}
		self.assertTrue(schedule)
		self.hide_by_permlevel("Sales Invoice", "payment_schedule")
		self.assertEqual(self.keys(self.masked("Receivable")) & schedule, schedule)
		grouped = pcal_gate.by_voucher_doctype(self.masked("Receivable"))
		self.assertEqual(grouped["Sales Invoice"], frozenset(schedule))
		self.assertEqual(self.masked("Payable"), [])  # Purchase Invoice keeps its table readable

	def test_nothing_masked_by_default(self):
		self.as_user()
		self.assertEqual(self.masked("Receivable"), [])
		self.assertEqual(self.masked("Payable"), [])

	def test_masked_entry_carries_the_translated_label(self):
		self.as_user()
		self.hide_by_permlevel("Sales Invoice", "due_date")
		(entry,) = self.masked("Receivable")
		self.assertIsInstance(entry, MaskedField)
		self.assertEqual(entry.label, frappe._(frappe.get_meta("Sales Invoice").get_field("due_date").label))

	def test_extra_voucher_doctypes_are_checked(self):
		user = self.user()
		frappe.get_doc("User", user).add_roles(
			"Stock User"
		)  # reads Stock Entry at level 0: only the mask is left
		frappe.clear_cache(user=user)
		frappe.set_user(user)
		self.hide_by_permlevel("Stock Entry", "posting_date")
		self.assertEqual(frappe.session.user, user)  # BN-28: the helper no longer leaves Administrator
		self.assertEqual(self.masked("Payable"), [])
		masked = pcal_gate.masked_fields("Payable", voucher_doctypes=("Stock Entry",))
		self.assertEqual(self.keys(masked), {("Stock Entry", "posting_date")})

	def test_unknown_side_refused(self):
		with self.assertRaises(frappe.ValidationError):
			pcal_gate.masked_fields("Both")

	def test_mask_list_covers_design_fields(self):
		for side, (invoice, party_fields, party_doctype, party_doctype_fields) in SIDE_DESIGN.items():
			listed = {}
			for entry in pcal_gate.mask_list(side):
				listed.setdefault(entry.doctype, set()).add(entry.fieldname)
			expected = {
				invoice: INVOICE_FIELDS | party_fields,
				"Payment Schedule": SCHEDULE_FIELDS,
				party_doctype: party_doctype_fields,
				**VOUCHER_FIELDS,
			}
			for doctype, fields in expected.items():
				missing = fields - listed.get(doctype, set())
				self.assertFalse(missing, f"{side}: {doctype} lacks {sorted(missing)}")
		# on_hold is a Purchase Invoice field; Sales Invoice has none
		self.assertIn(
			"on_hold",
			{e.fieldname for e in pcal_gate.mask_list("Payable") if e.doctype == "Purchase Invoice"},
		)
		self.assertNotIn("on_hold", {e.fieldname for e in pcal_gate.mask_list("Receivable")})

	def test_mask_list_keys_each_field_under_its_own_doctype(self):
		listed = pcal_gate.mask_list("Receivable")
		keys = [(e.doctype, e.fieldname) for e in listed]
		self.assertEqual(len(keys), len(set(keys)))
		due = {e.doctype: e.parent_doctype for e in listed if e.fieldname == "due_date"}
		self.assertEqual(due["Sales Invoice"], "Sales Invoice")
		self.assertEqual(due["Payment Schedule"], "Sales Invoice")
		self.assertEqual(due["Journal Entry"], "Journal Entry")
