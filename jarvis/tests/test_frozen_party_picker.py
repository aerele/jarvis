"""Frozen-party eligibility filters for transaction Link and Dynamic Link pickers."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from jarvis.chat.link_filters import draft_link_query_filters


def _df(fieldname, fieldtype="Link", options="Customer"):
	return SimpleNamespace(fieldname=fieldname, fieldtype=fieldtype, options=options)


def _mock_frappe(
	*,
	existing_doctypes=("Customer", "Supplier", "Company"),
	fields_by_doctype=None,
	company_roles=(),
	user_roles=("Sales User",),
):
	fields_by_doctype = fields_by_doctype or {
		"Customer": {"is_frozen"},
		"Supplier": {"is_frozen"},
		"Company": {"role_allowed_for_frozen_entries"},
	}

	def exists(dt, name=None):
		if dt == "DocType":
			return name in existing_doctypes
		return False

	def get_meta(dt):
		cols = fields_by_doctype.get(dt, set())
		return SimpleNamespace(has_field=lambda fieldname: fieldname in cols)

	return patch.multiple(
		"jarvis.chat.link_filters.frappe",
		db=SimpleNamespace(exists=exists),
		get_meta=get_meta,
		get_all=lambda *a, **kw: list(company_roles),
		get_roles=lambda *a, **kw: list(user_roles),
	)


class TestFrozenPartyPicker(TestCase):
	def test_sales_and_buying_link_pickers_exclude_frozen_parties(self):
		with _mock_frappe():
			for doctype in ("Sales Order", "Sales Invoice", "Delivery Note", "POS Invoice", "Dunning"):
				with self.subTest(doctype=doctype):
					self.assertEqual(
						draft_link_query_filters(doctype, _df("customer", "Link", "Customer")),
						[["Customer", "is_frozen", "=", 0]],
					)
			for doctype in ("Purchase Order", "Purchase Invoice", "Purchase Receipt", "Supplier Quotation"):
				with self.subTest(doctype=doctype):
					self.assertEqual(
						draft_link_query_filters(doctype, _df("supplier", "Link", "Supplier")),
						[["Supplier", "is_frozen", "=", 0]],
					)
			self.assertEqual(
				draft_link_query_filters(
					"Request for Quotation Supplier",
					_df("supplier", "Link", "Supplier"),
					parent_doctype="Request for Quotation",
					parentfield="suppliers",
				),
				[["Supplier", "is_frozen", "=", 0]],
			)

	def test_dynamic_party_pickers_carry_per_target_frozen_filters(self):
		with _mock_frappe():
			self.assertEqual(
				draft_link_query_filters("Quotation", _df("party_name", "Dynamic Link", "quotation_to")),
				[["Customer", "is_frozen", "=", 0]],
			)
			self.assertEqual(
				draft_link_query_filters(
					"Opportunity", _df("party_name", "Dynamic Link", "opportunity_from")
				),
				[["Customer", "is_frozen", "=", 0]],
			)
			self.assertEqual(
				draft_link_query_filters("Payment Entry", _df("party", "Dynamic Link", "party_type")),
				[["Customer", "is_frozen", "=", 0], ["Supplier", "is_frozen", "=", 0]],
			)
			self.assertEqual(
				draft_link_query_filters(
					"Journal Entry Account",
					_df("party", "Dynamic Link", "party_type"),
					parent_doctype="Journal Entry",
					parentfield="accounts",
				),
				[["Customer", "is_frozen", "=", 0], ["Supplier", "is_frozen", "=", 0]],
			)

	def test_frozen_entries_role_keeps_frozen_parties_pickable(self):
		with _mock_frappe(
			company_roles=["Accounts Manager"],
			user_roles=["Sales User", "Accounts Manager"],
		):
			self.assertEqual(
				draft_link_query_filters("Sales Order", _df("customer", "Link", "Customer")),
				[],
			)

	def test_unheld_company_frozen_role_still_excludes_frozen_parties(self):
		with _mock_frappe(
			company_roles=["Accounts Manager"],
			user_roles=["Sales User"],
		):
			self.assertEqual(
				draft_link_query_filters("Sales Order", _df("customer", "Link", "Customer")),
				[["Customer", "is_frozen", "=", 0]],
			)

	def test_missing_erpnext_doctypes_return_no_filters(self):
		with _mock_frappe(existing_doctypes=(), fields_by_doctype={}):
			self.assertEqual(
				draft_link_query_filters("Sales Order", _df("customer", "Link", "Customer")),
				[],
			)

	def test_custom_or_non_transaction_fields_do_not_inherit_frozen_filter(self):
		with _mock_frappe():
			for doctype, df, parent, table in (
				("Custom Sales Order", _df("customer", "Link", "Customer"), None, None),
				("Sales Order", _df("custom_customer", "Link", "Customer"), None, None),
				("Sales Order", _df("customer", "Link", "Lead"), None, None),
				("Customer", _df("customer", "Link", "Customer"), None, None),
				(
					"Request for Quotation Supplier",
					_df("supplier", "Link", "Supplier"),
					"Request for Quotation",
					"custom_suppliers",
				),
			):
				with self.subTest(doctype=doctype, fieldname=df.fieldname, table=table):
					self.assertEqual(draft_link_query_filters(doctype, df, parent, table), [])
