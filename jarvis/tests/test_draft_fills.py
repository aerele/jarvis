"""Tests for ``jarvis.learning.draft_fills``: Behavioural Learning findings turned
into fills for a draft (auto vs suggest, ERP-wins, permissions, live-finding
rules, silent forgetting, admin turn-off) and the ``draft_fills_api`` endpoint.

Every master a test reads (Payment Terms Templates, a selling Price List, a
Territory, Supplier Group, tax templates, Letter Head, Modes of Payment,
Warehouses, an Item) is created under the ``dfill-test`` prefix in
``setUpClass`` when missing and deleted again in ``tearDownClass``, so the
tests run (never skip) on a fresh CI site that never ran the setup wizard. The
Company is the site's own, or the shared ``_J2A`` test company
(jarvis.tests._erpnext_masters), which other suites also reuse and which is not
deleted.
"""

from __future__ import annotations

import json
from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.learning import draft_fills
from jarvis.tests import _singles_snapshot

JLP = "Jarvis Learned Pattern"
SETTINGS = "Jarvis Settings"
PFX = "dfill-test"


def _first(doctype, filters=None, offset=0):
	rows = frappe.get_all(doctype, filters=filters or {}, pluck="name", order_by="name asc", limit=offset + 1)
	return rows[offset] if len(rows) > offset else None


def _insert(doctype, **fields) -> str:
	return frappe.get_doc({"doctype": doctype, **fields}).insert(ignore_permissions=True).name


def _named(doctype, name, **fields) -> str:
	"""``doctype`` ``name`` (named by a field), inserted when missing."""
	return name if frappe.db.exists(doctype, name) else _insert(doctype, **fields)


def _of_company(doctype, filters, **fields) -> str:
	"""A company-scoped master (its name gets the company abbreviation), inserted when missing."""
	return frappe.db.get_value(doctype, filters) or _insert(doctype, **fields)


def ensure_masters() -> frappe._dict:
	"""The masters the draft-fill tests read, created under PFX when missing."""
	from jarvis.tests._erpnext_masters import ensure_item, ensure_ledger_company
	from jarvis.tests.payment_calendar_fixtures import ensure_group_root

	company = _first("Company") or ensure_ledger_company()
	currency = frappe.db.get_value("Company", company, "default_currency") or "INR"
	after_invoice = "Day(s) after invoice date"
	term = _named(
		"Payment Term",
		f"{PFX}-term",
		payment_term_name=f"{PFX}-term",
		invoice_portion=100,
		due_date_based_on=after_invoice,
		credit_days=30,
	)

	def terms(name, days):
		row = {"payment_term": term, "invoice_portion": 100, "due_date_based_on": after_invoice}
		return _named(
			"Payment Terms Template", name, template_name=name, terms=[{**row, "credit_days": days}]
		)

	def warehouse(name):
		return _of_company(
			"Warehouse",
			{"warehouse_name": name, "company": company},
			warehouse_name=name,
			company=company,
			is_group=0,
		)

	def tax(doctype, title):
		return _of_company(doctype, {"title": title, "company": company}, title=title, company=company)

	def mode(name):
		return _named("Mode of Payment", name, mode_of_payment=name, type="Cash")

	return frappe._dict(
		company=company,
		terms_a=terms(f"{PFX}-terms-a", 30),
		terms_b=terms(f"{PFX}-terms-b", 45),
		price_list=_named(
			"Price List",
			f"{PFX}-selling",
			price_list_name=f"{PFX}-selling",
			currency=currency,
			selling=1,
			enabled=1,
		),
		territory=_named(
			"Territory",
			f"{PFX}-territory",
			territory_name=f"{PFX}-territory",
			parent_territory=ensure_group_root("Territory"),
			is_group=0,
		),
		customer_root=ensure_group_root("Customer Group"),
		supplier_group=_named(
			"Supplier Group",
			f"{PFX}-supplier-group",
			supplier_group_name=f"{PFX}-supplier-group",
			parent_supplier_group=ensure_group_root("Supplier Group"),
			is_group=0,
		),
		sales_tax=tax("Sales Taxes and Charges Template", f"{PFX}-sales-tax"),
		purchase_tax=tax("Purchase Taxes and Charges Template", f"{PFX}-purchase-tax"),
		letter_head=_named(
			"Letter Head",
			f"{PFX}-letter-head",
			letter_head_name=f"{PFX}-letter-head",
			# Disabled: a site with no letter head would make the first one its
			# default (a site default the raw delete below would leave dangling).
			disabled=1,
		),
		mode_a=mode(f"{PFX}-mop-a"),
		mode_b=mode(f"{PFX}-mop-b"),
		wh_a=warehouse(f"{PFX}-wh-a"),
		wh_b=warehouse(f"{PFX}-wh-b"),
		cost_center=frappe.db.get_value("Cost Center", {"is_group": 0, "company": company}),
		item=ensure_item(f"{PFX}-item", is_stock_item=1),
	)


# Masters made by ensure_masters (the prefix keeps them apart from real ones), with
# the field that holds the prefix when it is not the name.
_MASTERS = (
	("Payment Terms Template", "name"),
	("Payment Term", "name"),
	("Price List", "name"),
	("Territory", "name"),
	("Supplier Group", "name"),
	("Sales Taxes and Charges Template", "title"),
	("Purchase Taxes and Charges Template", "title"),
	("Letter Head", "name"),
	("Mode of Payment", "name"),
	("Warehouse", "warehouse_name"),
	("Item", "name"),
)


def drop_masters() -> None:
	"""Delete what ensure_masters made, child rows included, and commit (the
	tests' own tearDown commits too, so the inserts were committed)."""
	for doctype, field in _MASTERS:
		names = frappe.get_all(doctype, filters={field: ["like", f"{PFX}%"]}, pluck="name")
		if not names:
			continue
		for df in frappe.get_meta(doctype).get_table_fields():
			frappe.db.delete(df.options, {"parenttype": doctype, "parent": ["in", names]})
		frappe.db.delete(doctype, {"name": ["in", names]})
	frappe.db.commit()


class DraftFillsCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		m = ensure_masters()
		frappe.db.commit()
		cls.masters = m
		cls.terms_a, cls.terms_b = m.terms_a, m.terms_b
		cls.price_list = m.price_list
		cls.territory = m.territory
		cls.company = m.company

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		drop_masters()
		super().tearDownClass()

	# The fill specs a test class works with. Real findings on the site (letter
	# head, naming series...) must not leak into a test about payment terms.
	SPECS = ("sell-customer-payment-terms", "sell-group-payment-terms", "sell-customer-price-list")

	def setUp(self):
		frappe.set_user("Administrator")
		specs = mock.patch.dict(
			draft_fills.FILL_SPECS, {k: draft_fills.FILL_SPECS[k] for k in self.SPECS}, clear=True
		)
		specs.start()
		self.addCleanup(specs.stop)
		self._settings_before = _singles_snapshot.snapshot(SETTINGS, ("pattern_autofill_enabled",))
		frappe.db.set_single_value(SETTINGS, "pattern_autofill_enabled", 1, update_modified=False)
		self.group = self._group(f"{PFX}-group")
		self.customer = self._customer(f"{PFX}-cust", self.group)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Jarvis Pattern Use", {"party": ["like", f"{PFX}%"]})
		mine = frappe.get_all(JLP, filters={"pattern_statement": ["like", f"{PFX}%"]}, pluck="name")
		mine += frappe.get_all(JLP, filters={"pattern_key": ["like", f"{PFX}%"]}, pluck="name")
		if mine:
			frappe.db.delete("Jarvis Pattern Use", {"pattern": ["in", mine]})
		frappe.db.delete(JLP, {"pattern_key": ["like", f"{PFX}%"]})
		frappe.db.delete(JLP, {"pattern_statement": ["like", f"{PFX}%"]})  # real-key fill findings
		frappe.db.delete("Customer", {"name": ["like", f"{PFX}%"]})
		frappe.db.delete("Customer Group", {"name": ["like", f"{PFX}%"]})
		_singles_snapshot.restore(SETTINGS, self._settings_before)
		frappe.db.commit()

	# -- fixtures ----------------------------------------------------------- #
	def _group(self, name):
		if not frappe.db.exists("Customer Group", name):
			frappe.get_doc(
				{
					"doctype": "Customer Group",
					"customer_group_name": name,
					"parent_customer_group": self.masters.customer_root,
				}
			).insert(ignore_permissions=True)
		return name

	def _customer(self, name, group, **fields):
		doc = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": name,
				"customer_group": group,
				"territory": self.territory,
				**fields,
			}
		).insert(ignore_permissions=True)
		return doc.name

	def _finding(
		self, detector_id, antecedent, consequent, status="Proposed", band="High", k=19, n=20, **fields
	):
		from jarvis.learning.executor import _pattern_key

		company = fields.pop("company", self.company)
		prev = frappe.flags.jarvis_pattern_engine
		frappe.flags.jarvis_pattern_engine = True
		try:
			doc = frappe.get_doc(
				{
					"doctype": JLP,
					"detector_id": detector_id,
					# Fill detectors are looked up by the engine's real key; others
					# keep a random test key.
					"pattern_key": (
						_pattern_key(detector_id, antecedent, company)
						if detector_id in draft_fills.fill_detectors()
						else f"{PFX}-{frappe.generate_hash(length=8)}"
					),
					"domain": "selling",
					"company": company,
					"pattern_statement": f"{antecedent} usually {consequent}",
					"skill_draft": f"- {antecedent} -> {consequent}",
					"status": status,
					"strength_band": band,
					"effective_sensitivity": "B" if "customer-" in detector_id else "A",
					"evidence": json.dumps(
						{
							"antecedent": antecedent,
							"consequent": consequent,
							"k": k,
							"n_rows": n,
							"band": band,
						}
					),
					**fields,
				}
			)
			doc.insert(ignore_permissions=True)
		finally:
			frappe.flags.jarvis_pattern_engine = prev
		return doc.name

	def _fills(self, doctype="Sales Invoice", user="Administrator", **values):
		values.setdefault("customer", self.customer)
		values.setdefault("company", self.company)
		return {f["field"]: f for f in draft_fills.compute_fills(doctype, values, user)}


class TestFills(DraftFillsCase):
	def test_customer_payment_terms_auto_fill(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		fill = self._fills()["payment_terms_template"]
		self.assertEqual(fill["value"], self.terms_a)
		self.assertEqual(fill["mode"], "auto")
		self.assertEqual(fill["pattern"], name)
		self.assertEqual(fill["evidence"], f"Used on 19 of the last 20 Sales Invoices for {self.customer}")
		self.assertTrue(fill["strong"])
		self.assertTrue(fill["can_save_default"])
		self.assertEqual(
			fill["master"], {"doctype": "Customer", "name": self.customer, "field": "payment_terms"}
		)

	def test_works_for_sales_order_too(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		self.assertIn("payment_terms_template", self._fills("Sales Order"))

	def test_medium_band_is_weak(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="Medium")
		self.assertFalse(self._fills()["payment_terms_template"]["strong"])

	def test_price_list_is_suggest_only(self):
		self._finding("sell-customer-price-list", self.customer, self.price_list)
		self.assertEqual(self._fills()["selling_price_list"]["mode"], "suggest")

	def test_a_different_draft_value_is_only_suggested(self):
		"""The draft already has another value (copied, or asked for in words the
		check misses, e.g. "Net 30" for "LRP Net 30"): the finding offers its value
		and says what it would replace, never fills it on its own."""
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		fill = self._fills(payment_terms_template=self.terms_b)["payment_terms_template"]
		self.assertEqual(
			(fill["mode"], fill["value"], fill["replaces"]), ("suggest", self.terms_a, self.terms_b)
		)

	def test_a_draft_value_equal_to_the_finding_is_matched_not_filled(self):
		# Jarvis often copies the value from past invoices: the card still says why.
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		fill = self._fills(payment_terms_template=self.terms_a, due_date="2099-01-01")[
			"payment_terms_template"
		]
		self.assertEqual((fill["mode"], fill["value"], fill["pattern"]), ("matched", self.terms_a, name))
		self.assertEqual(fill["evidence"], f"Used on 19 of the last 20 Sales Invoices for {self.customer}")

	def test_the_customer_finding_decides_even_when_the_group_matches(self):
		"""The customer's finding decides the field; the group's (which equals the
		copied value) does not get a "matched" note."""
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		self._finding("sell-group-payment-terms", self.group, self.terms_b)
		fill = self._fills(payment_terms_template=self.terms_b)["payment_terms_template"]
		self.assertEqual(
			(fill["mode"], fill["value"], fill["replaces"]), ("suggest", self.terms_a, self.terms_b)
		)

	def test_matched_price_list_is_matched_not_suggested(self):
		self._finding("sell-customer-price-list", self.customer, self.price_list)
		self.assertEqual(
			self._fills(selling_price_list=self.price_list)["selling_price_list"]["mode"], "matched"
		)

	def test_erp_default_wins_over_a_match(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		frappe.db.set_value("Customer", self.customer, "payment_terms", self.terms_a)
		self.assertEqual(self._fills(payment_terms_template=self.terms_a), {})

	def test_erp_customer_default_wins(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		frappe.db.set_value("Customer", self.customer, "payment_terms", self.terms_b)
		self.assertEqual(self._fills(), {})

	def test_erp_group_default_wins(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		frappe.db.set_value("Customer Group", self.group, "payment_terms", self.terms_b)
		self.assertEqual(self._fills(), {})

	def test_group_finding_fills_when_no_customer_finding(self):
		name = self._finding("sell-group-payment-terms", self.group, self.terms_b)
		fill = self._fills()["payment_terms_template"]
		self.assertEqual((fill["value"], fill["pattern"]), (self.terms_b, name))
		self.assertEqual(
			fill["master"], {"doctype": "Customer Group", "name": self.group, "field": "payment_terms"}
		)

	def test_customer_finding_beats_group_finding(self):
		self._finding("sell-group-payment-terms", self.group, self.terms_b)
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		self.assertEqual(self._fills()["payment_terms_template"]["value"], self.terms_a)

	def test_unsupported_doctype(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		self.assertEqual(self._fills("Purchase Order"), {})

	def test_other_company_finding_is_ignored(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a, company=self.company)
		self.assertEqual(self._fills(company="Some Other Co"), {})

	def test_missing_link_value_is_ignored(self):
		self._finding("sell-customer-payment-terms", self.customer, "No Such Terms Template")
		self.assertEqual(self._fills(), {})


class TestTypedValuesAndSpecialInvoices(DraftFillsCase):
	"""Payment terms never replace a due date or schedule the user typed, and POS,
	opening and return invoices get no fills."""

	def setUp(self):
		super().setUp()
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		self._finding("sell-customer-price-list", self.customer, self.price_list)

	def test_typed_due_date_keeps_payment_terms_empty(self):
		fills = self._fills(due_date="2099-12-31")
		self.assertNotIn("payment_terms_template", fills)
		self.assertIn("selling_price_list", fills)  # other fields still offered

	def test_typed_payment_schedule_keeps_payment_terms_empty(self):
		schedule = [{"due_date": "2099-12-31", "invoice_portion": 100}]
		self.assertNotIn("payment_terms_template", self._fills(payment_schedule=schedule))

	def test_empty_due_date_or_schedule_still_fills(self):
		for extra in ({"due_date": ""}, {"due_date": None}, {"payment_schedule": []}):
			self.assertIn("payment_terms_template", self._fills(**extra), extra)

	def test_erpnext_default_due_date_still_fills(self):
		"""With no payment terms ERPNext sets the due date to the posting (or bill)
		date, and the agent copies it into the draft: that is not a choice."""
		today = frappe.utils.today()
		cases = (
			{"posting_date": "2099-06-01", "due_date": "2099-06-01"},
			{"due_date": today},  # no posting date: today
			{"posting_date": "2099-06-01", "bill_date": "2099-05-20", "due_date": "2099-05-20"},
			{
				"posting_date": "2099-06-01",
				"payment_schedule": [{"due_date": "2099-06-01", "invoice_portion": 100}],
			},
		)
		for extra in cases:
			self.assertIn("payment_terms_template", self._fills(**extra), extra)

	def test_a_due_date_other_than_the_default_blocks(self):
		cases = (
			{"posting_date": "2099-06-01", "due_date": "2099-06-02"},
			{"posting_date": "2099-06-01", "bill_date": "2099-05-20", "due_date": "2099-06-01"},
			{"posting_date": "2099-06-01", "due_date": "next month"},  # not a date: keep it
			{"posting_date": "2099-06-01", "payment_schedule": [{"invoice_portion": 100}]},
			{"posting_date": "2099-06-01", "payment_schedule": "not a list"},
			{
				"posting_date": "2099-06-01",
				"payment_schedule": [
					{"due_date": "2099-06-01", "invoice_portion": 50},
					{"due_date": "2099-07-01", "invoice_portion": 50},
				],
			},
		)
		for extra in cases:
			self.assertNotIn("payment_terms_template", self._fills(**extra), extra)

	def test_sales_order_delivery_date_does_not_block(self):
		fills = self._fills("Sales Order", delivery_date="2099-12-31")
		self.assertIn("payment_terms_template", fills)

	def test_pos_invoice_gets_nothing(self):
		for flag in (1, "1", True):
			self.assertEqual(self._fills(is_pos=flag), {}, flag)
		self.assertIn("payment_terms_template", self._fills(is_pos=0))

	def test_opening_invoice_gets_nothing(self):
		for flag in ("Yes", "yes", 1, "1", True):
			self.assertEqual(self._fills(is_opening=flag), {}, flag)
		self.assertIn("payment_terms_template", self._fills(is_opening="No"))

	def test_return_invoice_gets_nothing(self):
		self.assertEqual(self._fills(is_return=1), {})

	def test_apply_to_create_leaves_a_typed_due_date_alone(self):
		args = {
			"doctype": "Sales Invoice",
			"values": {"customer": self.customer, "company": self.company, "due_date": "2099-12-31"},
		}
		out, filled, _s, _m = draft_fills.apply_to_create(args, None, "Administrator")
		self.assertEqual(filled, [])
		self.assertNotIn("payment_terms_template", out["values"])


class TestOffSwitchBlocksTheGroupFinding(DraftFillsCase):
	"""When the customer finding is off, forgotten or out of date, the customer
	group finding must not fill the same field instead."""

	def setUp(self):
		super().setUp()
		self.group_finding = self._finding("sell-group-payment-terms", self.group, self.terms_b, band="High")
		self.customer_finding = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)

	def test_group_finding_fills_when_the_customer_has_none(self):
		frappe.db.delete(JLP, {"name": self.customer_finding})
		self.assertEqual(self._fills()["payment_terms_template"]["value"], self.terms_b)

	def test_admin_turned_the_customer_finding_off(self):
		draft_fills.set_autofill(self.customer_finding, False)
		self.assertEqual(self._fills(), {})
		draft_fills.set_autofill(self.customer_finding, True)  # back on: customer wins again
		self.assertEqual(self._fills()["payment_terms_template"]["value"], self.terms_a)

	def test_customer_finding_forgotten(self):
		frappe.db.set_value(JLP, self.customer_finding, "autofill_forgotten_value", self.terms_a)
		self.assertEqual(self._fills(), {})

	def test_customer_finding_out_of_date(self):
		ev = json.loads(frappe.db.get_value(JLP, self.customer_finding, "evidence"))
		ev["recency"] = {"changed_on": "2026-10-01"}
		frappe.db.set_value(JLP, self.customer_finding, "evidence", json.dumps(ev))
		self.assertEqual(self._fills(), {})

	def test_really_rejected_customer_finding_does_not_block(self):
		"""A reviewer rejected the customer finding: it is not "off", it just does not exist."""
		frappe.db.set_value(JLP, self.customer_finding, {"status": "Rejected", "review_note": "wrong"})
		self.assertEqual(self._fills()["payment_terms_template"]["value"], self.terms_b)

	def test_company_specific_finding_off_does_not_fall_back_to_company_less(self):
		frappe.db.delete(JLP, {"name": self.customer_finding})
		specific = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		loose = self._finding("sell-customer-payment-terms", self.customer, self.terms_b, company=None)
		# Insert fills the user's default company; a company-less finding has none.
		frappe.db.set_value(JLP, loose, "company", None, update_modified=False)
		self.assertEqual(self._fills()["payment_terms_template"]["value"], self.terms_a)
		draft_fills.set_autofill(specific, False)
		self.assertEqual(self._fills(), {})

	def test_off_switch_blocks_only_its_own_field(self):
		self._finding("sell-customer-price-list", self.customer, self.price_list)
		draft_fills.set_autofill(self.customer_finding, False)
		self.assertEqual(list(self._fills()), ["selling_price_list"])


class TestEvidenceWords(DraftFillsCase):
	def test_group_fill_names_the_group(self):
		self._finding("sell-group-payment-terms", self.group, self.terms_a, k=55, n=55)
		fill = self._fills()["payment_terms_template"]
		self.assertEqual(
			fill["evidence"], f"Used on 55 of the last 55 Sales Invoices for customers in {self.group}"
		)

	def test_no_counts_falls_back_to_plain_words(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a, k=0, n=0)
		self.assertEqual(
			self._fills()["payment_terms_template"]["evidence"], "Learned from past Sales Invoices"
		)


class TestLiveFindingRules(DraftFillsCase):
	def test_really_rejected_is_not_used(self):
		self._finding(
			"sell-customer-payment-terms",
			self.customer,
			self.terms_a,
			status="Rejected",
			review_note="Not our policy",
		)
		self.assertEqual(self._fills(), {})

	def test_acknowledged_customer_finding_is_used(self):
		self._finding(
			"sell-customer-payment-terms",
			self.customer,
			self.terms_a,
			status="Rejected",
			review_note=draft_fills.ACK_NOTE,
		)
		self.assertIn("payment_terms_template", self._fills())

	def test_stale_and_snoozed_are_not_used(self):
		# One finding per (detector, customer, company) key, as the engine keeps it.
		for status in ("Stale", "Snoozed", "Superseded"):
			name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, status=status)
			self.assertEqual(self._fills(), {}, status)
			frappe.db.delete(JLP, name)

	def test_admin_turned_off(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a, autofill_off=1)
		self.assertEqual(self._fills(), {})

	def test_forgotten_value_until_the_finding_moves_on(self):
		name = self._finding(
			"sell-customer-payment-terms", self.customer, self.terms_a, autofill_forgotten_value=self.terms_a
		)
		self.assertEqual(self._fills(), {})
		# The nightly refresh moves the finding to a new value: auto-fill is back.
		frappe.db.set_value(
			JLP,
			name,
			"evidence",
			json.dumps({"antecedent": self.customer, "consequent": self.terms_b, "k": 9, "n_rows": 10}),
		)
		self.assertEqual(self._fills()["payment_terms_template"]["value"], self.terms_b)

	def test_recent_behaviour_change_is_not_filled(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		frappe.db.set_value(
			JLP,
			name,
			"evidence",
			json.dumps(
				{
					"antecedent": self.customer,
					"consequent": self.terms_a,
					"k": 19,
					"n_rows": 20,
					"recency": "behavior changed around 2026-08-28",
				}
			),
		)
		self.assertEqual(self._fills(), {})

	def test_ack_constant_matches_learned_api(self):
		from jarvis.chat import learned_api

		self.assertEqual(draft_fills.ACK_NOTE, learned_api.ACK_NOTE)


class TestSwitchesAndPermissions(DraftFillsCase):
	def test_site_switch_off(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		frappe.db.set_single_value(SETTINGS, "pattern_autofill_enabled", 0, update_modified=False)
		self.assertEqual(self._fills(), {})

	def test_site_config_kill_switch(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		with mock.patch.dict(frappe.conf, {"jarvis_draft_fills_disabled": 1}):
			self.assertEqual(self._fills(), {})

	def test_user_who_cannot_create_the_document_gets_nothing(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		with mock.patch(
			"frappe.has_permission", side_effect=lambda dt, ptype="read", **kw: dt != "Sales Invoice"
		):
			self.assertEqual(self._fills(), {})

	def test_user_who_cannot_read_the_customer_gets_nothing(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		with mock.patch("frappe.has_permission", side_effect=lambda dt, ptype="read", **kw: dt != "Customer"):
			self.assertEqual(self._fills(), {})

	def test_save_default_only_with_write_on_the_master(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)

		def perms(dt, ptype="read", **kw):
			return not (dt == "Customer" and ptype == "write")

		with mock.patch("frappe.has_permission", side_effect=perms):
			fill = self._fills()["payment_terms_template"]
		self.assertFalse(fill["can_save_default"])

	def test_never_raises(self):
		with mock.patch.object(draft_fills._Compute, "run", side_effect=RuntimeError("boom")):
			self.assertEqual(draft_fills.compute_fills("Sales Invoice", {"customer": "x"}), [])

	def test_endpoint(self):
		from jarvis.chat import draft_fills_api

		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		out = draft_fills_api.get_draft_fills(
			"Sales Invoice", json.dumps({"customer": self.customer, "company": self.company})
		)
		self.assertEqual([f["value"] for f in out["fills"]], [self.terms_a])
		self.assertEqual(draft_fills_api.get_draft_fills("Sales Invoice", "not json"), {"fills": []})


class TestApplyToCreate(DraftFillsCase):
	def _args(self, **values):
		values.setdefault("customer", self.customer)
		values.setdefault("company", self.company)
		return {"doctype": "Sales Invoice", "values": values}

	def test_auto_fill_goes_into_the_values_and_suggestions_do_not(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		self._finding("sell-customer-price-list", self.customer, self.price_list)
		original = self._args()
		args, filled, suggested, _m = draft_fills.apply_to_create(original, None, "Administrator")
		self.assertEqual(args["values"]["payment_terms_template"], self.terms_a)
		self.assertNotIn("selling_price_list", args["values"])
		self.assertNotIn("payment_terms_template", original["values"])  # caller's dict untouched
		self.assertEqual([f["field"] for f in filled], ["payment_terms_template"])
		self.assertEqual([s["field"] for s in suggested], ["selling_price_list"])
		self.assertEqual(
			filled[0]["evidence"], f"Used on 19 of the last 20 Sales Invoices for {self.customer}"
		)

	def test_a_matching_value_is_returned_as_matched_and_left_alone(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		original = self._args()
		original["values"]["payment_terms_template"] = self.terms_a
		args, filled, suggested, matched = draft_fills.apply_to_create(original, None, "Administrator")
		self.assertEqual((filled, suggested), ([], []))
		self.assertEqual([m["field"] for m in matched], ["payment_terms_template"])
		self.assertEqual(args["values"], original["values"])

	def test_no_finding_returns_the_call_unchanged(self):
		original = self._args()
		args, filled, suggested, _m = draft_fills.apply_to_create(original, None, "Administrator")
		self.assertIs(args, original)
		self.assertEqual((filled, suggested), ([], []))

	def test_only_fields_fills_just_the_kept_fields(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		args, filled, _s, _m = draft_fills.apply_to_create(
			self._args(), None, "Administrator", only_fields={"payment_terms_template"}
		)
		self.assertEqual(args["values"]["payment_terms_template"], self.terms_a)
		self.assertEqual([f["field"] for f in filled], ["payment_terms_template"])

	def test_only_fields_fills_a_suggestion_the_user_chose(self):
		self._finding("sell-customer-price-list", self.customer, self.price_list)
		args, filled, suggested, _m = draft_fills.apply_to_create(
			self._args(), None, "Administrator", only_fields={"selling_price_list"}
		)
		self.assertEqual(args["values"]["selling_price_list"], self.price_list)
		self.assertEqual(([f["field"] for f in filled], suggested), (["selling_price_list"], []))

	def test_a_suggestion_is_not_filled_unless_chosen(self):
		self._finding("sell-customer-price-list", self.customer, self.price_list)
		args, filled, suggested, _m = draft_fills.apply_to_create(
			self._args(), None, "Administrator", only_fields={"payment_terms_template"}
		)
		self.assertNotIn("selling_price_list", args["values"])
		self.assertEqual([f["field"] for f in suggested], ["selling_price_list"])

	# -- the in-chat draft's Create (apply_draft_pattern_fields) ---------------- #
	def _draft(self, values, fields):
		return draft_fills.apply_draft_pattern_fields(
			"Sales Invoice", self._args(**values)["values"], fields, None, "Administrator"
		)

	def test_draft_kept_fill_is_saved_and_tracked(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		values, filled = self._draft({"payment_terms_template": self.terms_a}, ["payment_terms_template"])
		self.assertEqual(values["payment_terms_template"], self.terms_a)
		self.assertEqual(
			[(m["field"], m["value"]) for m in filled], [("payment_terms_template", self.terms_a)]
		)

	def test_draft_edit_in_the_panel_wins_and_is_still_tracked(self):
		# Tracked with the pattern's value, so the saved document settles as "Changed".
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		values, filled = self._draft({"payment_terms_template": self.terms_b}, ["payment_terms_template"])
		self.assertEqual(values["payment_terms_template"], self.terms_b)
		self.assertEqual([m["value"] for m in filled], [self.terms_a])

	def test_draft_field_cleared_in_the_panel_stays_blank_and_untracked(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		for cleared in ({}, {"payment_terms_template": ""}):
			values, filled = self._draft(cleared, ["payment_terms_template"])
			self.assertFalse(values.get("payment_terms_template"))
			self.assertEqual(filled, [])

	def test_draft_used_suggestion_is_saved_and_tracked(self):
		self._finding("sell-customer-price-list", self.customer, self.price_list)
		values, filled = self._draft({"selling_price_list": self.price_list}, ["selling_price_list"])
		self.assertEqual(values["selling_price_list"], self.price_list)
		self.assertEqual([m["field"] for m in filled], ["selling_price_list"])

	def test_draft_field_with_no_live_pattern_is_kept_but_not_tracked(self):
		# The admin turned the pattern off after the card showed it: the user's value
		# is saved as typed, nothing is tracked.
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		frappe.db.set_value(JLP, name, "autofill_off", 1)
		values, filled = self._draft({"payment_terms_template": self.terms_a}, ["payment_terms_template"])
		self.assertEqual((values["payment_terms_template"], filled), (self.terms_a, []))

	def test_draft_other_fields_pass_through(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		values, _f = self._draft(
			{"payment_terms_template": self.terms_a, "remarks": "x"}, ["payment_terms_template"]
		)
		self.assertEqual((values["remarks"], values["customer"]), ("x", self.customer))

	def test_draft_no_pattern_fields_changes_nothing(self):
		original = self._args(payment_terms_template=self.terms_b)["values"]
		values, filled = draft_fills.apply_draft_pattern_fields(
			"Sales Invoice", original, [], None, "Administrator"
		)
		self.assertEqual((values, filled), (original, []))

	def test_only_fields_leaves_a_cleared_or_turned_off_field_blank(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		for kept in (set(), {"some_other_field"}):
			original = self._args(payment_terms_template="")
			args, filled, _s, _m = draft_fills.apply_to_create(
				original, None, "Administrator", only_fields=kept
			)
			self.assertEqual(args["values"]["payment_terms_template"], "", kept)
			self.assertEqual(filled, [], kept)

	def test_skipped_in_file_box_conversations(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		with mock.patch.object(draft_fills, "_machine_conversation", return_value=True):
			args, filled, _s, _m = draft_fills.apply_to_create(self._args(), "conv-x", "Administrator")
		self.assertEqual(filled, [])
		self.assertNotIn("payment_terms_template", args["values"])

	def _conv(self, **fields):
		conv = frappe.get_doc({"doctype": "Jarvis Conversation", "title": f"{PFX}-conv", **fields}).insert(
			ignore_permissions=True
		)
		self.addCleanup(lambda: frappe.delete_doc("Jarvis Conversation", conv.name, force=True))
		return conv.name

	def test_skipped_in_a_real_file_box_conversation(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		conv = self._conv(file_box=1)
		args, filled, _s, _m = draft_fills.apply_to_create(self._args(), conv, "Administrator")
		self.assertEqual(filled, [])
		self.assertNotIn("payment_terms_template", args["values"])

	def test_skipped_when_a_real_macro_run_owns_the_conversation(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		conv = self._conv()
		run = frappe.get_doc({"doctype": "Jarvis Macro Run", "conversation": conv}).insert(
			ignore_permissions=True
		)
		self.addCleanup(lambda: frappe.delete_doc("Jarvis Macro Run", run.name, force=True))
		args, filled, _s, _m = draft_fills.apply_to_create(self._args(), conv, "Administrator")
		self.assertEqual(filled, [])
		self.assertNotIn("payment_terms_template", args["values"])

	def test_skipped_when_a_real_agent_run_owns_the_conversation(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		conv = self._conv()
		run = frappe.get_doc({"doctype": "Jarvis Agent Run", "conversation": conv}).insert(
			ignore_permissions=True
		)
		self.addCleanup(lambda: frappe.delete_doc("Jarvis Agent Run", run.name, force=True))
		args, filled, _s, _m = draft_fills.apply_to_create(self._args(), conv, "Administrator")
		self.assertEqual(filled, [])
		self.assertNotIn("payment_terms_template", args["values"])

	def test_park_carries_the_fill_and_the_marker(self):
		from jarvis import api
		from jarvis.chat import pending_confirm

		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		captured = {}
		real_mint = pending_confirm.mint

		def spy(**kwargs):
			captured.update(kwargs)
			return real_mint(**kwargs)

		with (
			mock.patch("jarvis.chat.pending_confirm.mint", side_effect=spy),
			# A real Sales Invoice trial needs items and stock: stub the trial run only.
			mock.patch("jarvis.api._run_preview", return_value={"would": {}}),
		):
			r = api._run_tool("create_doc", self._args())
		self.assertEqual(r["data"]["status"], "pending_confirmation")
		sealed_args = captured.get("args") or captured.get("tool_args") or {}
		self.assertEqual(sealed_args["values"]["payment_terms_template"], self.terms_a)
		card = captured["preview"]["card"]
		self.assertEqual([f["value"] for f in card["pattern_fills"]], [self.terms_a])
		# The one-approval key (#777) is the proposal AS MADE, not the filled values:
		# the reply's twin draft hashes the unfilled ones.
		from jarvis.chat.one_approval import create_key

		original = self._args()
		self.assertEqual(card["proposal_key"], create_key(original["doctype"], original["values"]))
		self.assertNotEqual(card["proposal_key"], create_key(original["doctype"], sealed_args["values"]))
		# ...and the fill is tracked, waiting for the saved document.
		uses = frappe.get_all(
			"Jarvis Pattern Use",
			filters={"party": self.customer},
			fields=["field", "filled_value", "outcome"],
		)
		self.assertEqual(
			[(u.field, u.filled_value, u.outcome) for u in uses],
			[("payment_terms_template", self.terms_a, "Pending")],
		)


class TestUseRowsNeverBlockDeletes(DraftFillsCase):
	def test_a_tracked_document_and_user_can_still_be_deleted(self):
		"""A use row links its saved document and the user for 90 days: it must not
		block deleting either (Frappe refuses unless the doctype is listed)."""
		self.assertIn("Jarvis Pattern Use", frappe.get_hooks("ignore_links_on_delete"))
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		todo = frappe.get_doc({"doctype": "ToDo", "description": f"{PFX} tracked"}).insert()
		frappe.get_doc(
			{
				"doctype": "Jarvis Pattern Use",
				"user": "Administrator",
				"pattern": name,
				"ref_doctype": "ToDo",
				"document": todo.name,
				"party": self.customer,
				"field": "payment_terms_template",
				"filled_value": self.terms_a,
				"outcome": "Kept",
			}
		).insert(ignore_permissions=True)
		frappe.delete_doc("ToDo", todo.name)  # raises LinkExistsError if the use row blocks it
		self.assertFalse(frappe.db.exists("ToDo", todo.name))


class TestQuietFailuresAreLogged(DraftFillsCase):
	def _logged(self, title):
		return frappe.db.count("Error Log", {"method": title})

	def test_an_unreadable_card_settles_nothing_and_says_so(self):
		before = self._logged("draft fills: card JSON unreadable")
		self.assertEqual(draft_fills.card_fills("{not json"), [])
		self.assertEqual(self._logged("draft fills: card JSON unreadable"), before + 1)
		self.assertEqual(draft_fills.card_fills(None), [])  # no card: not an error
		self.assertEqual(self._logged("draft fills: card JSON unreadable"), before + 1)

	def test_a_failed_compute_names_the_draft(self):
		with mock.patch.object(draft_fills._Compute, "run", side_effect=RuntimeError("boom")):
			self.assertEqual(draft_fills.compute_fills("Sales Invoice", {}, "Administrator", "conv-x"), [])
		log = frappe.get_all(
			"Error Log",
			filters={"method": "draft fills: compute failed"},
			fields=["error"],
			order_by="creation desc",
			limit=1,
		)[0]
		self.assertIn("doctype=Sales Invoice", log.error)
		self.assertIn("conversation=conv-x", log.error)

	def test_parse_keeps_valid_falsy_json(self):
		from jarvis.chat.draft_fills_api import _parse

		self.assertEqual(_parse("0", "d"), 0)
		self.assertEqual(_parse("[]", "d"), [])
		self.assertEqual(_parse("null", "d"), "d")
		self.assertEqual(_parse("{bad", "d"), "d")
		self.assertEqual(_parse(None, "d"), "d")


class TestRecordAndSettleAreAllOrNothing(DraftFillsCase):
	"""record_uses and _settle write several rows in a loop: a mid-loop failure
	must undo the whole batch (a savepoint), not leave some fills tracked and
	others not -- which would misread as "the user changed it" later."""

	def test_a_failed_insert_leaves_no_use_rows_behind(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		filled = [
			{"pattern": name, "field": "payment_terms_template", "value": self.terms_a, "strong": True},
			{"pattern": name, "field": "selling_price_list", "value": self.price_list, "strong": False},
		]
		real_insert = frappe.model.document.Document.insert
		calls = []

		def flaky_insert(self, *a, **kw):
			if self.doctype != "Jarvis Pattern Use":
				return real_insert(self, *a, **kw)  # not our row (e.g. Error Log itself)
			calls.append(self.field)
			if len(calls) == 2:
				raise RuntimeError("boom on the second row")
			return real_insert(self, *a, **kw)

		with mock.patch.object(frappe.model.document.Document, "insert", flaky_insert):
			draft_fills.record_uses("Sales Invoice", {"customer": self.customer}, filled, None)
		self.assertEqual(len(calls), 2)  # the failure really did happen mid-loop
		self.assertEqual(frappe.db.count("Jarvis Pattern Use", {"pattern": name}), 0)

	def test_a_failed_settle_leaves_no_row_half_updated(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		rows = [
			frappe.get_doc(
				{
					"doctype": "Jarvis Pattern Use",
					"user": "Administrator",
					"pattern": name,
					"ref_doctype": "Sales Invoice",
					"party": self.customer,
					"field": field,
					"filled_value": self.terms_a,
					"strong": 1,
					"outcome": "Pending",
				}
			).insert(ignore_permissions=True)
			for field in ("payment_terms_template", "selling_price_list")
		]
		doc = frappe._dict(
			doctype="Sales Invoice",
			name="SINV-TEST-0001",
			owner="Administrator",
			customer=self.customer,
			payment_terms_template=self.terms_a,
		)
		real_set_value = frappe.db.set_value
		calls = []

		def flaky_set_value(doctype, name_, *a, **kw):
			if doctype == "Jarvis Pattern Use":
				calls.append(name_)
				if len(calls) == 2:
					raise RuntimeError("boom on the second row")
			return real_set_value(doctype, name_, *a, **kw)

		pairs = {(name, "payment_terms_template"), (name, "selling_price_list")}
		with mock.patch.object(frappe.db, "set_value", side_effect=flaky_set_value):
			with self.assertRaises(RuntimeError):
				draft_fills._settle(doc, pairs, None)
		self.assertEqual(len(calls), 2)  # the failure really did happen mid-loop
		outcomes = {r.name: frappe.db.get_value("Jarvis Pattern Use", r.name, "outcome") for r in rows}
		self.assertEqual(set(outcomes.values()), {"Pending"})  # neither row was left "Kept"/"Changed"

	def test_a_deadlock_is_never_swallowed(self):
		"""InnoDB's own rollback after a deadlock already dropped the whole
		transaction: the document's own after_insert must see that, not a
		caught-and-logged no-op that leaves the caller thinking it saved."""
		doc = frappe._dict(doctype="Sales Invoice", name="SINV-TEST-0002", owner="Administrator")
		doc.flags = {"jarvis_created": True}
		prev = frappe.flags.jarvis_confirmed_fills
		frappe.flags.jarvis_confirmed_fills = {"pairs": {("some-pattern", "some_field")}}
		try:
			with mock.patch.object(draft_fills, "_settle", side_effect=frappe.QueryDeadlockError("x")):
				with self.assertRaises(frappe.QueryDeadlockError):
					draft_fills.on_document_created(doc)
		finally:
			frappe.flags.jarvis_confirmed_fills = prev


class TestSaveDefault(DraftFillsCase):
	def test_writes_the_customer_default(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		out = draft_fills.save_default(name, "Administrator")
		self.assertEqual(
			(out["doctype"], out["field"], out["value"]), ("Customer", "payment_terms", self.terms_a)
		)
		self.assertEqual(frappe.db.get_value("Customer", self.customer, "payment_terms"), self.terms_a)
		# ERP now has the default: no more fill.
		self.assertEqual(self._fills(), {})

	def test_group_finding_writes_the_group_default(self):
		name = self._finding("sell-group-payment-terms", self.group, self.terms_b)
		draft_fills.save_default(name, "Administrator")
		self.assertEqual(frappe.db.get_value("Customer Group", self.group, "payment_terms"), self.terms_b)

	def test_never_overwrites_an_existing_default(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		frappe.db.set_value("Customer", self.customer, "payment_terms", self.terms_b)
		with self.assertRaises(frappe.ValidationError):
			draft_fills.save_default(name, "Administrator")
		self.assertEqual(frappe.db.get_value("Customer", self.customer, "payment_terms"), self.terms_b)

	def test_needs_write_permission(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		with mock.patch("frappe.has_permission", return_value=False):
			with self.assertRaises(frappe.PermissionError):
				draft_fills.save_default(name, "Administrator")

	def test_refuses_a_pattern_that_is_off_or_not_fillable(self):
		off = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, autofill_off=1)
		with self.assertRaises(frappe.ValidationError):
			draft_fills.save_default(off, "Administrator")
		other = self._finding("cfg-naming-series", "Sales Invoice", "ACC-SINV-.YYYY.-")
		with self.assertRaises(frappe.ValidationError):
			draft_fills.save_default(other, "Administrator")

	def test_price_list_default(self):
		name = self._finding("sell-customer-price-list", self.customer, self.price_list)
		draft_fills.save_default(name, "Administrator")
		self.assertEqual(
			frappe.db.get_value("Customer", self.customer, "default_price_list"), self.price_list
		)


class TestSilentForgetting(DraftFillsCase):
	"""A fill is settled only by a document made from the confirmed card that
	carried it, and a pattern is forgotten only when enough DIFFERENT users
	changed it within the window (one user never stops it for everyone)."""

	USE = "Jarvis Pattern Use"

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete(self.USE, {"user": ["like", f"{PFX}%"]})
		for name in frappe.get_all("User", {"name": ["like", f"{PFX}%"]}, pluck="name"):
			frappe.delete_doc("User", name, force=True, ignore_permissions=True)
		super().tearDown()

	def _user(self, n):
		email = f"{PFX}-u{n}@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": f"dfill {n}", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		return email

	def _marker(self, pattern, value=None, field="payment_terms_template"):
		return {"pattern": pattern, "field": field, "value": value or self.terms_a}

	def _park(self, pattern, strong=False, user="Administrator", value=None, conversation=None):
		marker = {**self._marker(pattern, value), "strong": strong}
		draft_fills.record_uses("Sales Invoice", {"customer": self.customer}, [marker], conversation, user)
		return [marker]

	def _save(
		self,
		terms,
		owner="Administrator",
		via_jarvis=True,
		fills=None,
		pattern=None,
		conversation=None,
		parked_at=None,
	):
		"""A document made by Jarvis. ``fills`` (or ``pattern``) are the confirmed
		card's markers; with neither, the document did not come from a card with fills."""
		if fills is None and pattern:
			fills = [self._marker(pattern)]
		doc = frappe._dict(
			doctype="Sales Invoice",
			name=f"{PFX}-SINV-{frappe.generate_hash(length=6)}",
			owner=owner,
			customer=self.customer,
			payment_terms_template=terms,
			flags=frappe._dict(jarvis_created=via_jarvis),
		)
		with draft_fills.confirmed_fills_context(fills, conversation, parked_at=parked_at):
			draft_fills.on_document_created(doc)
		return doc.name

	def _change_by(self, pattern, user, strong=False):
		self._park(pattern, strong=strong, user=user)
		self._save(self.terms_b, owner=user, pattern=pattern)

	def _outcomes(self):
		return [
			(u.outcome, u.final_value)
			for u in frappe.get_all(
				self.USE,
				filters={"party": self.customer},
				fields=["outcome", "final_value"],
				order_by="creation asc",
			)
		]

	def _weak(self):
		return self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="Medium")

	def test_kept_value_does_not_forget(self):
		name = self._weak()
		self._park(name)
		self._save(self.terms_a, pattern=name)
		self.assertEqual(self._outcomes(), [("Kept", self.terms_a)])
		self.assertIn("payment_terms_template", self._fills())

	def test_one_user_never_stops_a_weak_pattern_for_everyone(self):
		name = self._weak()
		u1 = self._user(1)
		self._change_by(name, u1)
		self._change_by(name, u1)  # the same user again
		self.assertEqual([o for o, _v in self._outcomes()], ["Changed", "Changed"])
		self.assertFalse(frappe.db.get_value(JLP, name, "autofill_forgotten_value"))
		self.assertIn("payment_terms_template", self._fills())

	def test_a_card_parked_a_week_ago_still_settles_on_confirm(self):
		"""A parked card never expires on its own (confirmed only days later is
		routine, not an edge case): confirming it must still find its own Pattern
		Use rows, not miss them because they are older than MATCH_WINDOW_HOURS."""
		name = self._weak()
		self._park(name)
		row = frappe.get_all(self.USE, filters={"party": self.customer}, pluck="name")[0]
		parked_at = frappe.utils.add_to_date(frappe.utils.now_datetime(), days=-7)
		frappe.db.set_value(self.USE, row, "creation", parked_at)
		self._save(self.terms_a, pattern=name, parked_at=parked_at)
		self.assertEqual(self._outcomes(), [("Kept", self.terms_a)])

	def test_a_real_create_doc_insert_settles_through_the_real_hook(self):
		"""Every other settle test here builds a frappe._dict by hand and calls
		on_document_created directly, so none of them exercise the real wiring:
		hooks.py's wildcard after_insert -> a REAL Document.insert() firing it.
		This one does, through the actual create_doc tool."""
		from jarvis.tools import create_doc

		name = self._weak()
		use_name = frappe.get_doc(
			{
				"doctype": self.USE,
				"user": "Administrator",
				"pattern": name,
				"ref_doctype": "ToDo",
				"field": "description",
				"filled_value": "value-from-pattern",
				"strong": 0,
				"outcome": "Pending",
			}
		).insert(ignore_permissions=True)
		fills = [{"pattern": name, "field": "description", "value": "value-from-pattern"}]
		with draft_fills.confirmed_fills_context(fills, None):
			res = create_doc.create_doc("ToDo", {"description": "value-from-pattern"})
		self.addCleanup(lambda: frappe.delete_doc("ToDo", res["name"], force=True, ignore_permissions=True))
		outcome, final_value, document = frappe.db.get_value(
			self.USE, use_name.name, ["outcome", "final_value", "document"]
		)
		self.assertEqual((outcome, final_value, document), ("Kept", "value-from-pattern", res["name"]))

	def test_weak_pattern_forgotten_on_the_second_user(self):
		name = self._weak()
		self._change_by(name, self._user(1))
		self._change_by(name, self._user(2))
		self.assertEqual(frappe.db.get_value(JLP, name, "autofill_forgotten_value"), self.terms_a)
		self.assertEqual(self._fills(), {})
		# Silent: the finding itself is untouched.
		self.assertEqual(frappe.db.get_value(JLP, name, "status"), "Proposed")

	def test_strong_pattern_needs_three_users(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="High")
		self._change_by(name, self._user(1), strong=True)
		self._change_by(name, self._user(2), strong=True)
		self.assertIn("payment_terms_template", self._fills())  # two users: still filling
		self._change_by(name, self._user(3), strong=True)
		self.assertEqual(self._fills(), {})

	def test_changes_outside_the_window_do_not_count(self):
		name = self._weak()
		self._change_by(name, self._user(1))
		old = frappe.utils.add_days(frappe.utils.now_datetime(), -(draft_fills.FORGET_WINDOW_DAYS + 1))
		frappe.db.sql("update `tabJarvis Pattern Use` set creation=%s where pattern=%s", (old, name))
		self._change_by(name, self._user(2))
		self.assertFalse(frappe.db.get_value(JLP, name, "autofill_forgotten_value"))

	def test_changed_rows_without_a_document_do_not_count(self):
		"""Changed rows with no saved document (``document`` unset) are not counted."""
		name = self._weak()
		for n in (1, 2):
			self._park(name, user=self._user(n))
		frappe.db.sql(
			"update `tabJarvis Pattern Use` set outcome='Changed', final_value=%s where pattern=%s",
			(self.terms_b, name),
		)
		self.assertFalse(draft_fills._maybe_forget(name, self.terms_a, False))

	def test_new_value_from_the_nightly_scan_fills_again(self):
		name = self._weak()
		self._change_by(name, self._user(1))
		self._change_by(name, self._user(2))
		self.assertEqual(self._fills(), {})
		frappe.db.set_value(
			JLP,
			name,
			"evidence",
			json.dumps({"antecedent": self.customer, "consequent": self.terms_b, "k": 9, "n_rows": 10}),
		)
		self.assertEqual(self._fills()["payment_terms_template"]["value"], self.terms_b)

	def test_a_document_without_the_cards_fills_settles_nothing(self):
		"""Jarvis made the invoice, but not from the card that carried the fill."""
		name = self._weak()
		self._park(name)
		self._save(self.terms_b)  # no confirmed fills
		self.assertEqual(self._outcomes(), [("Pending", None)])

	def test_another_patterns_card_does_not_settle_this_fill(self):
		name = self._weak()
		self._park(name)
		other = self._finding("sell-customer-price-list", self.customer, self.price_list)
		self._save(self.terms_b, fills=[self._marker(other, self.price_list, "selling_price_list")])
		self.assertEqual(self._outcomes(), [("Pending", None)])

	def test_a_card_in_another_chat_does_not_settle_this_fill(self):
		name = self._weak()
		self._park(name)  # parked with no conversation
		self._save(self.terms_b, pattern=name, conversation=f"{PFX}-other-chat")
		self.assertEqual(self._outcomes(), [("Pending", None)])

	def test_another_users_document_is_not_matched(self):
		name = self._weak()
		self._park(name, user="Administrator")
		self._save(self.terms_b, owner=self._user(9), pattern=name)
		self.assertEqual(self._outcomes(), [("Pending", None)])
		self.assertIn("payment_terms_template", self._fills())

	def test_only_the_newest_card_counts(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="High")
		self._park(name, strong=True)
		self._park(name, strong=True)
		self._save(self.terms_a, pattern=name)
		self.assertEqual(sorted(o for o, _v in self._outcomes()), ["Expired", "Kept"])

	def test_old_unconfirmed_fill_is_not_matched(self):
		name = self._weak()
		self._park(name)
		frappe.db.sql(
			"update `tabJarvis Pattern Use` set creation = %s where party = %s",
			(frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-25), self.customer),
		)
		self._save(self.terms_b, pattern=name)
		self.assertEqual(self._outcomes(), [("Pending", None)])
		# daily_housekeeping is a real scheduler job: unscoped by design (it expires or
		# deletes rows for the WHOLE site, not just this test's) and commits as it goes.
		# Neither belongs in a test: no-op its commit, and undo everything it touched
		# (real rows it may have swept up included) the moment the assertion below has
		# read it, before tearDown's own cleanup commit.
		sp = "test_housekeeping_guard"
		frappe.db.savepoint(sp)
		try:
			with mock.patch.object(frappe.db, "commit"):
				draft_fills.daily_housekeeping()
			self.assertEqual(self._outcomes(), [("Expired", None)])
		finally:
			frappe.db.rollback(save_point=sp)

	def test_a_document_saved_outside_jarvis_settles_nothing(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		self._park(name)
		self._save(self.terms_b, via_jarvis=False, pattern=name)  # the ERPNext form
		self.assertEqual(self._outcomes(), [("Pending", None)])

	def test_context_restores_the_previous_state(self):
		before = frappe.flags.jarvis_confirmed_fills
		with draft_fills.confirmed_fills_context([self._marker("JLP-x")], "c1"):
			self.assertEqual(frappe.flags.jarvis_confirmed_fills["conversation"], "c1")
		self.assertEqual(frappe.flags.jarvis_confirmed_fills, before)
		with draft_fills.confirmed_fills_context([], "c1"):  # no fills: nothing armed
			self.assertEqual(frappe.flags.jarvis_confirmed_fills, before)

	def test_card_fills_reads_a_dict_or_json(self):
		m = [self._marker("JLP-x")]
		self.assertEqual(draft_fills.card_fills({"pattern_fills": m}), m)
		self.assertEqual(draft_fills.card_fills(json.dumps({"pattern_fills": m})), m)
		self.assertEqual(draft_fills.card_fills("not json"), [])
		self.assertEqual(draft_fills.card_fills(None), [])
		self.assertEqual(draft_fills.card_fills({"pattern_fills": "x"}), [])

	def test_confirm_paths_settle_inside_the_context(self):
		import inspect

		from jarvis.chat import actions_api
		from jarvis.chat.pending_actions import _execute

		self.assertIn("confirmed_fills_context", inspect.getsource(actions_api.apply_action))
		legacy = inspect.getsource(actions_api._dispatch_call)
		self.assertIn('record.get("preview")', legacy)  # legacy records keep the card there
		self.assertIn("card_fills", legacy)
		self.assertIn("card_fills", inspect.getsource(_execute._dispatch))

	def test_create_doc_marks_its_documents(self):
		import inspect

		from jarvis.tools import create_doc

		self.assertIn("doc.flags.jarvis_created = True", inspect.getsource(create_doc._insert_one))

	def test_settle_never_raises_into_the_save(self):
		with mock.patch.object(draft_fills, "_settle", side_effect=RuntimeError("boom")):
			with draft_fills.confirmed_fills_context([self._marker("JLP-x")]):
				draft_fills.on_document_created(
					frappe._dict(doctype="Sales Invoice", flags=frappe._dict(jarvis_created=True))
				)

	def test_hook_is_registered(self):
		"""Every doctype: naming series fills any doctype."""
		hooks = frappe.get_hooks("doc_events")
		self.assertIn("jarvis.learning.draft_fills.on_document_created", hooks["*"]["after_insert"])


class TestSkillCleanup(DraftFillsCase):
	"""Auto-fill patterns stay in the pushed skill, in their own section: the agent
	leaves those fields to auto-fill in a private chat and applies them itself in
	the flows auto-fill skips. Suggest-only patterns stay ordinary bullets."""

	def _approved_a(self, detector_id, antecedent, consequent):
		return self._finding(
			detector_id, antecedent, consequent, status="Approved", effective_sensitivity="A"
		)

	def _compiled(self):
		from jarvis.learning import compiler

		return compiler.compile_domain_skills()

	def _names(self):
		return {n for spec in self._compiled().values() for n in spec["pattern_names"]}

	def _body(self):
		return "\n".join(spec["body"] for spec in self._compiled().values())

	def test_auto_and_suggest_patterns_both_stay_in_the_skill(self):
		filled = self._approved_a("sell-group-payment-terms", self.group, self.terms_a)
		suggested = self._approved_a("sell-customer-price-list", self.customer, self.price_list)
		self.assertLessEqual({filled, suggested}, self._names())

	def test_auto_patterns_get_their_own_section(self):
		filled = self._approved_a("sell-group-payment-terms", self.group, self.terms_a)
		suggested = self._approved_a("sell-customer-price-list", self.customer, self.price_list)
		body = self._body()
		section = body.index("## Filled by auto-fill in private chats")
		self.assertGreater(body.index(f"({filled})"), section)
		self.assertLess(body.index(f"({suggested})"), section)
		self.assertIn("File Box", body[section:])

	def test_autofill_section_does_not_depend_on_the_switch(self):
		# The skill is built at Apply; autofill can be switched off afterwards. So the
		# section must never tell the agent to leave these fields out unconditionally.
		self._approved_a("sell-group-payment-terms", self.group, self.terms_a)
		body = self._body()
		section = body[body.index("## Filled by auto-fill in private chats") :]
		self.assertNotIn("leave these", section)
		self.assertNotIn("out of create_doc", section)
		self.assertIn("unless the card already shows", section)
		self.assertIn("switched off", section)

	def test_with_autofill_off_there_is_no_autofill_section(self):
		filled = self._approved_a("sell-group-payment-terms", self.group, self.terms_a)
		frappe.db.set_single_value(SETTINGS, "pattern_autofill_enabled", 0, update_modified=False)
		self.assertIn(filled, self._names())
		self.assertNotIn("## Filled by auto-fill", self._body())

	def test_handled_detectors_are_the_auto_only_ones(self):
		from jarvis.learning import compiler

		handled = compiler.autofill_handled_detectors()
		self.assertIn("sell-group-payment-terms", handled)
		self.assertNotIn("sell-customer-price-list", handled)  # suggest only


class TestAutofillAdmin(DraftFillsCase):
	def _row(self, name):
		return next(r for r in draft_fills.autofill_overview() if r["name"] == name)

	def test_overview_shows_state_and_counts(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		for outcome in ("Kept", "Kept", "Changed"):
			frappe.get_doc(
				{
					"doctype": "Jarvis Pattern Use",
					"user": "Administrator",
					"pattern": name,
					"ref_doctype": "Sales Invoice",
					"party": self.customer,
					"field": "payment_terms_template",
					"filled_value": self.terms_a,
					"outcome": outcome,
				}
			).insert(ignore_permissions=True)
		row = self._row(name)
		self.assertEqual((row["state"], row["filled"], row["kept"], row["changed"]), ("on", 3, 2, 1))
		self.assertEqual(
			(row["for"], row["for_kind"], row["field"], row["value"]),
			(self.customer, "Customer", "Payment Terms", self.terms_a),
		)

	def test_states(self):
		off = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, autofill_off=1)
		self.assertEqual(self._row(off)["state"], "off")
		forgot = self._finding(
			"sell-customer-price-list",
			self.customer,
			self.price_list,
			autofill_forgotten_value=self.price_list,
		)
		self.assertEqual(self._row(forgot)["state"], "forgotten")
		rejected = self._finding(
			"sell-group-payment-terms", self.group, self.terms_b, status="Rejected", review_note="No"
		)
		self.assertNotIn(rejected, [r["name"] for r in draft_fills.autofill_overview()])

	def test_turn_off_and_on(self):
		name = self._finding(
			"sell-customer-payment-terms", self.customer, self.terms_a, autofill_forgotten_value=self.terms_a
		)
		draft_fills.set_autofill(name, False)
		self.assertEqual(frappe.db.get_value(JLP, name, "autofill_off"), 1)
		draft_fills.set_autofill(name, True)
		row = frappe.db.get_value(JLP, name, ["autofill_off", "autofill_forgotten_value"], as_dict=True)
		self.assertEqual((row.autofill_off, row.autofill_forgotten_value), (0, None))
		self.assertIn("payment_terms_template", self._fills())  # forget cleared: fills again

	def test_refuses_a_pattern_that_does_not_fill(self):
		other = self._finding("sell-quotation-validity", "org", "30")
		with self.assertRaises(frappe.ValidationError):
			draft_fills.set_autofill(other, False)

	def test_endpoints_are_reviewer_only(self):
		from jarvis.chat import learned_api

		self.assertIn("rows", learned_api.list_autofill_patterns())
		from jarvis.tests._role_guard import enforced_role_guards

		frappe.set_user("Guest")
		try:
			# Frappe 15's only_for() skips the role check under the test runner.
			with enforced_role_guards(), self.assertRaises(frappe.PermissionError):
				learned_api.list_autofill_patterns()
		finally:
			frappe.set_user("Administrator")


class TestAutofillSwitch(FrappeTestCase):
	FIELDS = ("pattern_autofill_enabled",)

	def setUp(self):
		frappe.set_user("Administrator")
		self._snap = _singles_snapshot.snapshot(SETTINGS, self.FIELDS)

	def tearDown(self):
		frappe.set_user("Administrator")
		_singles_snapshot.restore(SETTINGS, self._snap)
		frappe.db.commit()

	def test_analysis_settings_read_and_write_the_autofill_switch(self):
		from jarvis.chat import learned_api

		out = learned_api.set_learning_settings({"pattern_autofill_enabled": 0})
		self.assertEqual(out["settings"]["pattern_autofill_enabled"], 0)
		self.assertFalse(draft_fills.enabled())
		out = learned_api.set_learning_settings({"pattern_autofill_enabled": 1})
		self.assertEqual(out["settings"]["pattern_autofill_enabled"], 1)
		self.assertTrue(draft_fills.enabled())


class TestSkillCandidatesKeepAutofill(DraftFillsCase):
	"""An org-level finding auto-fill uses is still a skill candidate: applying it
	is how the agent gets it for the flows auto-fill skips (the rest is in
	test_skill_candidates.py)."""

	def test_autofill_findings_are_candidates(self):
		from jarvis.chat import learned_api

		autofill_org = self._finding(
			"sell-group-payment-terms", self.group, self.terms_a, effective_sensitivity="A", surfaced=1
		)
		names = [r["name"] for r in learned_api.list_skill_candidates()["rows"]]
		self.assertIn(autofill_org, names)
		self.assertEqual(learned_api.pending_learned_count(), len(names))


class TestInChatDraftRoute(DraftFillsCase):
	"""The in-chat draft (```jarvis-action``` fence -> Create -> apply_action)."""

	def test_draft_fields_by_name_or_label_reach_the_fills(self):
		from jarvis.chat import draft_fills_api

		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		for fields in (
			[{"label": "customer", "value": self.customer}],  # fieldname as label
			[{"label": "Customer", "value": self.customer}],  # real label
			[{"label": "x", "fieldname": "customer", "value": self.customer}],
		):
			out = draft_fills_api.get_draft_fills(
				"Sales Order", json.dumps({"company": self.company}), json.dumps(fields)
			)
			self.assertEqual([f["value"] for f in out["fills"]], [self.terms_a], fields)

	def test_terms_the_agent_copied_are_only_suggested(self):
		from jarvis.chat import draft_fills_api

		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		fields = [
			{"label": "Customer", "value": self.customer},
			{"label": "Payment Terms Template", "value": self.terms_b},
		]
		out = draft_fills_api.get_draft_fills(
			"Sales Order", json.dumps({"company": self.company}), json.dumps(fields)
		)
		self.assertEqual(
			[(f["mode"], f["value"], f.get("replaces")) for f in out["fills"]],
			[("suggest", self.terms_a, self.terms_b)],
		)

	def test_terms_labelled_like_the_fill_note_are_read(self):
		"""The agent labels payment_terms_template "Payment Terms" (its label is
		"Payment Terms Template") and copies the due date those terms give. The
		terms are read, so the due date does not hide them: the same value is
		matched, another one is only suggested."""
		from jarvis.chat import draft_fills_api

		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		for draft_terms, expected in (
			(self.terms_a, [("matched", self.terms_a, None)]),
			(self.terms_b, [("suggest", self.terms_a, self.terms_b)]),
		):
			fields = [
				{"label": "Customer", "value": self.customer},
				{"label": "Posting Date", "value": "2099-06-01"},
				{"label": "Payment Terms", "value": draft_terms},
				{"label": "Due Date", "value": "2099-07-16"},
			]
			out = draft_fills_api.get_draft_fills(
				"Sales Invoice", json.dumps({"company": self.company}), json.dumps(fields)
			)
			got = [
				(f["mode"], f["value"], f.get("replaces"))
				for f in out["fills"]
				if f["field"] == "payment_terms_template"
			]
			self.assertEqual(got, expected, draft_terms)

	def test_a_typed_due_date_by_any_label_blocks_payment_terms(self):
		"""Sales Invoice labels due_date "Payment Due Date"; the agent writes "Due
		Date". The panel maps both (like the frontend), so no fill is shown."""
		from jarvis.chat import draft_fills_api

		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		for label in ("Due Date", "due date", "Payment Due Date", "due_date"):
			fields = [
				{"label": "Customer", "value": self.customer},
				{"label": label, "value": "2099-12-31"},
			]
			out = draft_fills_api.get_draft_fills(
				"Sales Invoice", json.dumps({"company": self.company}), json.dumps(fields)
			)
			self.assertEqual(out["fills"], [], label)

	def test_the_agents_default_due_date_does_not_block_the_panel(self):
		"""The draft the agent writes carries ERPNext's own due date (the posting
		date) as "Payment Due Date": the fill is still offered."""
		from jarvis.chat import draft_fills_api

		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		fields = [
			{"label": "Customer", "value": self.customer},
			{"label": "Posting Date", "value": "2099-06-01"},
			{"label": "Payment Due Date", "value": "2099-06-01"},
			{"label": "Payment Terms Template", "value": ""},
		]
		out = draft_fills_api.get_draft_fills(
			"Sales Invoice", json.dumps({"company": self.company}), json.dumps(fields)
		)
		self.assertIn("payment_terms_template", [f["field"] for f in out["fills"]])

	def test_label_resolution_matches_the_frontend(self):
		from jarvis.chat import draft_fills_api

		fields = [
			{"label": "Due Date", "value": "2099-12-31"},
			{"label": "Price List", "value": "Wholesale"},
			{"label": "Posting Date", "value": "2026-12-02"},
			{"label": "Customer", "value": "X"},
			{"label": "no such field at all", "value": "y"},
			{"label": "Customer", "value": {"nested": 1}},
		]
		self.assertEqual(
			draft_fills_api._fields_to_values("Sales Invoice", fields),
			{
				"due_date": "2099-12-31",
				"selling_price_list": "Wholesale",
				"posting_date": "2026-12-02",
				"customer": "X",
			},
		)

	def test_label_resolution_edge_cases(self):
		from types import SimpleNamespace as F

		from jarvis.chat import draft_fills_api

		resolve = draft_fills_api._resolve_label
		a = F(fieldname="party", label="Customer Name", reqd=0, fieldtype="Data")
		b = F(fieldname="customer_name", label="Name", reqd=0, fieldtype="Data")
		# a label beats another field's fieldname, as in the panel's map
		self.assertIs(resolve([b, a], "Customer Name"), a)
		self.assertIs(resolve([a, b], "Customer Name"), a)
		# two fields contain the text: none, unless exactly one is required
		c = F(fieldname="terms_one", label="Payment Terms One", reqd=0, fieldtype="Link")
		d = F(fieldname="terms_two", label="Payment Terms Two", reqd=0, fieldtype="Link")
		self.assertIsNone(resolve([c, d], "Payment Terms"))
		d.reqd = 1
		self.assertIs(resolve([c, d], "Payment Terms"), d)
		self.assertIsNone(resolve([c, d], ""))
		self.assertIsNone(resolve([c, d], None))

	def test_table_label_is_not_read_as_a_value(self):
		from jarvis.chat import draft_fills_api

		# "Items" is the items table, not group_same_items, which only contains it
		out = draft_fills_api._fields_to_values(
			"Sales Invoice",
			[{"label": "Items", "value": "1 item"}, {"fieldname": "items", "value": "x"}],
		)
		self.assertEqual(out, {})

	def test_a_known_fieldname_is_used_as_is(self):
		from jarvis.chat import draft_fills_api

		out = draft_fills_api._fields_to_values(
			"Sales Invoice",
			[
				{"fieldname": "due_date", "label": "Anything", "value": "2099-12-31"},
				{"fieldname": "no_such_field", "label": "Posting Date", "value": "2026-12-02"},
			],
		)
		self.assertEqual(out, {"due_date": "2099-12-31", "posting_date": "2026-12-02"})

	def test_apply_action_hook_is_in_place(self):
		import inspect

		from jarvis.chat import actions_api

		src = inspect.getsource(actions_api.apply_action)
		self.assertIn("draft_fills.apply_draft_pattern_fields", src)
		self.assertIn("draft_fills.record_uses", src)
		# fills only the fields the draft showed and the user kept
		self.assertIn('a.get("pattern_fields")', src)


class TestAutofillDescriptions(DraftFillsCase):
	def test_customer_fill_is_described(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		row = next(r for r in draft_fills.autofill_overview() if r["name"] == name)
		self.assertEqual(
			row["applies_to"],
			f"When anyone creates a Sales Invoice, Sales Order or Quotation for customer {self.customer}, "
			f"Payment Terms is filled with {self.terms_a}.",
		)
		self.assertIn("how often it was used", row["how"])
		self.assertTrue(row["learned_from"].startswith("Learned from 19 of 20 past Sales Invoice documents"))

	def test_group_and_suggest_fills_are_described(self):
		g = self._finding("sell-group-payment-terms", self.group, self.terms_b)
		p = self._finding("sell-customer-price-list", self.customer, self.price_list)
		rows = {r["name"]: r for r in draft_fills.autofill_overview()}
		self.assertIn(f"a customer in group {self.group}", rows[g]["applies_to"])
		self.assertIn("is suggested for Price List", rows[p]["applies_to"])
		self.assertIn("never filled on its own", rows[p]["how"])


# --------------------------------------------------------------------------- #
# Every doctype: header and item-row fills, override rule, agent examples
# --------------------------------------------------------------------------- #
_REAL_USER_TEXT = draft_fills._user_text


class AllDoctypesCase(FrappeTestCase):
	"""Tests for the fill specs beyond payment terms and price list. The finding
	lookup (``_find_patterns``, covered by the tests above) is replaced by
	``self.found``, so real findings on the site never collide with test ones."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.masters = ensure_masters()
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		drop_masters()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		self._settings_before = _singles_snapshot.snapshot(SETTINGS, ("pattern_autofill_enabled",))
		frappe.db.set_single_value(SETTINGS, "pattern_autofill_enabled", 1, update_modified=False)
		self.company = self.masters.company
		self.found: dict[tuple, str] = {}
		finder = mock.patch.object(draft_fills, "_find_patterns", side_effect=self._find_many)
		finder.start()
		self.addCleanup(finder.stop)
		said = mock.patch.object(draft_fills, "_user_text", return_value="")
		self.user_text = said.start()
		self.addCleanup(said.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		mine = frappe.get_all(JLP, filters={"pattern_key": ["like", f"{PFX}%"]}, pluck="name")
		if mine:
			frappe.db.delete("Jarvis Pattern Use", {"pattern": ["in", mine]})
			frappe.db.delete(JLP, {"name": ["in", mine]})
		for dt in ("Supplier", "Customer", "Customer Group", "Terms and Conditions"):
			frappe.db.delete(dt, {"name": ["like", f"{PFX}%"]})
		_singles_snapshot.restore(SETTINGS, self._settings_before)
		frappe.db.commit()

	def _find_many(self, pairs, company):
		return {(d, a): self._find(d, a, company) for d, a in pairs}

	def _find(self, detector_id, antecedent, company):
		consequent = self.found.get((detector_id, antecedent))
		if consequent is None:
			return None, False
		return {
			"name": f"{PFX}-{detector_id}",
			"consequent": consequent,
			"k": 30,
			"n": 30,
			"strong": True,
			"level": "A",
			"company": company,
		}, False

	def _fills(self, doctype, conversation=None, **values):
		values.setdefault("company", self.company)
		return {
			f["field"]: f for f in draft_fills.compute_fills(doctype, values, "Administrator", conversation)
		}

	def _need(self, *records):
		# ensure_masters made every record these tests read: a missing one is a bug.
		self.assertTrue(all(records), "a test master is missing")


class TestHeaderFillsForOtherDoctypes(AllDoctypesCase):
	def _supplier(self, **fields):
		name = f"{PFX}-supp"
		if not frappe.db.exists("Supplier", name):
			frappe.get_doc(
				{
					"doctype": "Supplier",
					"supplier_name": name,
					"supplier_group": self.masters.supplier_group,
					**fields,
				}
			).insert(ignore_permissions=True)
		return name

	def test_supplier_payment_terms_on_purchase_invoice_and_order(self):
		terms = self.masters.terms_a
		supp = self._supplier()
		self.found[("buy-supplier-payment-terms-realized", supp)] = terms
		for dt in ("Purchase Invoice", "Purchase Order"):
			fill = self._fills(dt, supplier=supp)["payment_terms_template"]
			self.assertEqual((fill["value"], fill["mode"]), (terms, "auto"))
			self.assertEqual(fill["master"], {"doctype": "Supplier", "name": supp, "field": "payment_terms"})

	def test_supplier_master_default_wins(self):
		terms = self.masters.terms_a
		supp = self._supplier(payment_terms=terms)
		self.found[("buy-supplier-payment-terms-realized", supp)] = terms
		self.assertNotIn("payment_terms_template", self._fills("Purchase Invoice", supplier=supp))

	def test_supplier_tax_template_is_only_suggested(self):
		tax = self.masters.purchase_tax
		supp = self._supplier()
		self.found[("buy-supplier-tax-template", supp)] = tax
		self.assertEqual(self._fills("Purchase Order", supplier=supp)["taxes_and_charges"]["mode"], "suggest")

	def test_purchase_invoice_update_stock_is_only_suggested(self):
		self.found[("buy-pi-update-stock", "org")] = "1"
		fill = self._fills("Purchase Invoice")["update_stock"]
		self.assertEqual((fill["value"], fill["mode"]), (1, "suggest"))

	def test_quotation_valid_till_is_days_after_the_quotation_date(self):
		self.found[("sell-quotation-validity", "org")] = "45"
		fill = self._fills("Quotation", transaction_date="2026-12-01")["valid_till"]
		self.assertEqual((fill["value"], fill["mode"]), ("2027-01-15", "auto"))
		self.assertIn("Valid for 45 days", fill["evidence"])

	def test_letter_head_and_terms_are_two_fills(self):
		letter_head = self.masters.letter_head
		tc = frappe.get_doc(
			{"doctype": "Terms and Conditions", "title": f"{PFX}-tc", "terms": "Net terms"}
		).insert(ignore_permissions=True)
		self.found[("sell-tc-letterhead", "org:letter_head")] = letter_head
		self.found[("sell-tc-letterhead", "org:tc_name")] = tc.name
		fills = self._fills("Sales Invoice")
		self.assertEqual(fills["letter_head"]["value"], letter_head)
		self.assertEqual(fills["tc_name"]["value"], tc.name)

	def test_mode_of_payment_follows_the_payment_type(self):
		mode = self.masters.mode_a
		self.found[("acct-mode-of-payment", "Receive")] = mode
		self.assertEqual(
			self._fills("Payment Entry", payment_type="Receive")["mode_of_payment"]["value"], mode
		)
		self.assertNotIn("mode_of_payment", self._fills("Payment Entry", payment_type="Pay"))

	def test_work_order_bom(self):
		# The BOM itself is not built here (it needs a costed, submitted bill of
		# materials): only the link check is answered, the lookup is the real one.
		item, bom = self.masters.item, f"{PFX}-BOM"
		real_exists = frappe.db.exists

		def bom_exists(doctype, *args, **kwargs):
			return doctype == "BOM" or real_exists(doctype, *args, **kwargs)

		self.found[("mfg-default-bom-usage", item)] = bom
		with mock.patch.object(frappe.db, "exists", side_effect=bom_exists):
			fills = self._fills("Work Order", production_item=item)
		self.assertEqual(fills["bom_no"]["value"], bom)

	def test_stock_entry_route_fills_both_warehouses(self):
		source, target = self.masters.wh_a, self.masters.wh_b
		self.found[("stock-entry-purpose-mix", "Material Transfer")] = f"{source} to {target}"
		fills = self._fills("Stock Entry", purpose="Material Transfer")
		self.assertEqual((fills["from_warehouse"]["value"], fills["to_warehouse"]["value"]), (source, target))

	def test_stock_entry_route_with_one_side_fills_one_warehouse(self):
		target = self.masters.wh_a
		self.found[("stock-entry-purpose-mix", "Material Receipt")] = f" to {target}"
		fills = self._fills("Stock Entry", purpose="Material Receipt")
		self.assertNotIn("from_warehouse", fills)
		self.assertEqual(fills["to_warehouse"]["value"], target)

	def test_naming_series_fills_any_doctype_with_one(self):
		options = (frappe.get_meta("Journal Entry").get_field("naming_series").options or "").split("\n")
		series = options[0].strip()
		self.found[("cfg-naming-series", "Journal Entry")] = series
		self.assertEqual(self._fills("Journal Entry")["naming_series"]["value"], series)
		self.assertTrue(draft_fills.supports("Journal Entry"))
		self.assertFalse(draft_fills.supports("ToDo"))

	def test_naming_series_not_in_the_options_is_ignored(self):
		self.found[("cfg-naming-series", "Journal Entry")] = "NO-SUCH-.####"
		self.assertNotIn("naming_series", self._fills("Journal Entry"))

	def test_party_segment_tax_template_is_suggested(self):
		tax = self.masters.sales_tax
		group = _named(
			"Customer Group",
			f"{PFX}-seg-group",
			customer_group_name=f"{PFX}-seg-group",
			parent_customer_group=self.masters.customer_root,
			is_group=0,
		)
		cust = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": f"{PFX}-segcust",
				"customer_type": "Company",
				"customer_group": group,
				"territory": self.masters.territory,
			}
		).insert(ignore_permissions=True)
		antecedent = "Customer.customer_type=Company"
		frappe.flags.jarvis_pattern_engine = True
		try:
			frappe.get_doc(
				{
					"doctype": JLP,
					"detector_id": "acct-party-tax-template",
					"pattern_key": f"{PFX}-{frappe.generate_hash(length=8)}",
					"domain": "accounts",
					"pattern_statement": f"{PFX} segment",
					"skill_draft": "- x",
					"status": "Proposed",
					"evidence": json.dumps(
						{
							"antecedent": antecedent,
							"consequent": tax,
							"segment_field": "Customer.customer_type",
						}
					),
				}
			).insert(ignore_permissions=True)
		finally:
			frappe.flags.jarvis_pattern_engine = False
		self.found[("acct-party-tax-template", antecedent)] = tax
		fill = self._fills("Sales Invoice", customer=cust.name)["taxes_and_charges"]
		self.assertEqual((fill["value"], fill["mode"]), (tax, "suggest"))


class TestItemRowFills(AllDoctypesCase):
	"""The ERP's own row defaults (Item Default, the company's last resort) are
	answered per test, so a site's real defaults never decide (or skip) a test."""

	def setUp(self):
		super().setUp()
		self.item = self.masters.item
		self.group = frappe.db.get_value("Item", self.item, "item_group")
		self.wh = self.masters.wh_a
		self.cc = self.masters.cost_center
		self._need(self.item, self.group, self.wh, self.cc)
		self.item_defaults = {}  # {fieldname: value} Item Default answers
		self.company_values = {}  # {fieldname: value} Company answers
		self.company_warehouse = None
		for name, side_effect in (
			("_read_item_default", lambda _self, item, field: self.item_defaults.get(field)),
			("_company_value", lambda _self, field: self.company_values.get(field)),
			("_company_warehouse", lambda _self: self.company_warehouse),
		):
			patcher = mock.patch.object(draft_fills._Compute, name, autospec=True, side_effect=side_effect)
			patcher.start()
			self.addCleanup(patcher.stop)

	def _rows(self, **row):
		return [{"item_code": self.item, "qty": 1, **row}]

	def test_warehouse_by_item_group(self):
		self.found[("stock-itemgroup-warehouse", self.group)] = self.wh
		fill = self._fills("Sales Invoice", items=self._rows())["items.0.warehouse"]
		self.assertEqual((fill["value"], fill["mode"]), (self.wh, "auto"))
		self.assertIn("(row 1", fill["label"])

	def test_one_warehouse_for_every_row_wins(self):
		self.found[("stock-itemgroup-warehouse", self.group)] = self.wh
		self.assertNotIn(
			"items.0.warehouse", self._fills("Sales Invoice", set_warehouse=self.wh, items=self._rows())
		)

	def test_item_default_warehouse_wins(self):
		self.found[("stock-itemgroup-warehouse", self.group)] = self.wh
		self.item_defaults["default_warehouse"] = self.wh
		self.assertNotIn("items.0.warehouse", self._fills("Sales Invoice", items=self._rows()))

	def test_company_default_warehouse_wins(self):
		self.found[("stock-itemgroup-warehouse", self.group)] = self.wh
		self.company_warehouse = self.wh
		self.assertNotIn("items.0.warehouse", self._fills("Sales Invoice", items=self._rows()))

	def test_company_default_cost_center_wins(self):
		self.found[("acct-cost-center-dimension", self.wh)] = self.cc
		self.company_values["cost_center"] = self.cc
		self.assertNotIn(
			"items.0.cost_center", self._fills("Sales Invoice", items=self._rows(warehouse=self.wh))
		)

	def test_cost_center_by_warehouse(self):
		self.found[("acct-cost-center-dimension", self.wh)] = self.cc
		fill = self._fills("Sales Invoice", items=self._rows(warehouse=self.wh))["items.0.cost_center"]
		self.assertEqual(fill["value"], self.cc)

	def test_row_fills_chain_warehouse_to_cost_center_in_one_pass(self):
		self.found[("stock-itemgroup-warehouse", self.group)] = self.wh
		self.found[("acct-cost-center-dimension", self.wh)] = self.cc
		fills = self._fills("Sales Invoice", items=self._rows())
		self.assertEqual(fills["items.0.warehouse"]["value"], self.wh)
		self.assertEqual(fills["items.0.cost_center"]["value"], self.cc)

	def test_lookups_are_made_once_per_compute(self):
		"""A long invoice asks the same questions per row and per pass: each
		finding and each item's defaults are read once."""
		self.found[("stock-itemgroup-warehouse", self.group)] = self.wh
		rows = self._rows() * 20
		self._fills("Sales Invoice", items=rows)
		calls = draft_fills._find_patterns.call_args_list
		self.assertLessEqual(len(calls), 2)  # one batched query per pass, not one per field
		looked_up = [pair for c in calls for pair in c.args[0]]
		self.assertEqual(len(looked_up), len(set(looked_up)))
		item_reads = [c.args[1:] for c in draft_fills._Compute._read_item_default.call_args_list]
		self.assertEqual(len(item_reads), len(set(item_reads)))

	def test_uom_is_only_suggested(self):
		uom = _first("UOM")
		self.found[("stock-uom-conversion", self.group)] = uom
		self.assertEqual(self._fills("Sales Order", items=self._rows())["items.0.uom"]["mode"], "suggest")

	def test_stock_uom_sentinel_is_not_a_value(self):
		self.found[("stock-uom-conversion", self.group)] = "__stock_uom__"
		self.assertNotIn("items.0.uom", self._fills("Sales Order", items=self._rows()))

	def test_timesheet_billing_rate_is_only_suggested(self):
		self.found[("proj-timesheet-rate-defaults", "Consulting")] = "1500"
		fill = self._fills("Timesheet", time_logs=[{"activity_type": "Consulting"}])[
			"time_logs.0.billing_rate"
		]
		self.assertEqual((fill["value"], fill["mode"]), (1500.0, "suggest"))

	def test_apply_to_create_fills_rows_and_leaves_the_call_alone(self):
		self.found[("stock-itemgroup-warehouse", self.group)] = self.wh
		original = {"doctype": "Sales Invoice", "values": {"company": self.company, "items": self._rows()}}
		args, filled, _s, _m = draft_fills.apply_to_create(original, None, "Administrator")
		self.assertEqual(args["values"]["items"][0]["warehouse"], self.wh)
		self.assertNotIn("warehouse", original["values"]["items"][0])
		self.assertEqual([m["field"] for m in filled], ["items.0.warehouse"])

	def test_draft_row_edit_wins_and_a_cleared_row_stays_blank(self):
		other = self.masters.wh_b
		self.found[("stock-itemgroup-warehouse", self.group)] = self.wh
		values = {"company": self.company, "items": self._rows(warehouse=other) + self._rows()}
		final, filled = draft_fills.apply_draft_pattern_fields(
			"Sales Invoice", values, ["items.0.warehouse", "items.1.warehouse"], None, "Administrator"
		)
		self.assertEqual(final["items"][0]["warehouse"], other)  # the edit wins
		self.assertNotIn("warehouse", final["items"][1])  # cleared: blank
		self.assertEqual([m["field"] for m in filled], ["items.0.warehouse"])


class TestOverrideRule(AllDoctypesCase):
	def setUp(self):
		super().setUp()
		self.terms_a, self.terms_b = self.masters.terms_a, self.masters.terms_b
		self.mode, self.mode_b = self.masters.mode_a, self.masters.mode_b
		self.found[("acct-mode-of-payment", "Receive")] = self.mode

	def test_a_copied_value_is_only_suggested(self):
		fill = self._fills("Payment Entry", payment_type="Receive", mode_of_payment=self.mode_b)[
			"mode_of_payment"
		]
		self.assertEqual((fill["mode"], fill["value"], fill["replaces"]), ("suggest", self.mode, self.mode_b))
		args, filled, suggested, _m = draft_fills.apply_to_create(
			{
				"doctype": "Payment Entry",
				"values": {
					"company": self.company,
					"payment_type": "Receive",
					"mode_of_payment": self.mode_b,
				},
			},
			None,
			"Administrator",
		)
		self.assertEqual(args["values"]["mode_of_payment"], self.mode_b)  # never changed on its own
		self.assertEqual((filled, [s["field"] for s in suggested]), ([], ["mode_of_payment"]))

	def test_a_value_the_user_typed_stays(self):
		self.user_text.return_value = f"record a receipt by {self.mode_b} please".lower()
		fills = self._fills("Payment Entry", "conv-x", payment_type="Receive", mode_of_payment=self.mode_b)
		self.assertNotIn("mode_of_payment", fills)

	def test_a_suggest_fill_offers_instead_of_replacing(self):
		self.found[("buy-pi-update-stock", "org")] = "1"
		fill = self._fills("Purchase Invoice", update_stock=0)["update_stock"]
		self.assertEqual((fill["mode"], fill["replaces"]), ("suggest", "0"))
		args, filled, suggested, _m = draft_fills.apply_to_create(
			{"doctype": "Purchase Invoice", "values": {"company": self.company, "update_stock": 0}},
			None,
			"Administrator",
		)
		self.assertEqual(args["values"]["update_stock"], 0)  # never changed on its own
		self.assertEqual([s["field"] for s in suggested], ["update_stock"])

	def test_replacing_terms_drops_the_agents_due_date(self):
		"""The agent's due date and schedule belong to the terms it copied:
		ERPNext works them out again from the new terms."""
		fill = {"field": "payment_terms_template", "value": self.terms_a, "replaces": self.terms_b}
		values = draft_fills._apply(
			{"payment_terms_template": self.terms_b, "due_date": "2027-01-17", "payment_schedule": [{}]},
			[fill],
		)
		self.assertEqual(values["payment_terms_template"], self.terms_a)
		self.assertNotIn("due_date", values)
		self.assertNotIn("payment_schedule", values)

	def test_user_text_reads_only_the_owners_own_messages(self):
		self.assertEqual(_REAL_USER_TEXT(None, "me@example.com"), "")
		with (
			mock.patch.object(frappe.db, "get_value", return_value="someone-else@example.com"),
			mock.patch.object(frappe, "get_all", return_value=["Use  Net 30 please"]) as get_all,
		):
			self.assertEqual(_REAL_USER_TEXT("conv", "me@example.com"), "")
			get_all.assert_not_called()
		with (
			mock.patch.object(frappe.db, "get_value", return_value="me@example.com"),
			mock.patch.object(frappe, "get_all", return_value=["Use  Net 30 please"]),
		):
			self.assertIn("use net 30 please", _REAL_USER_TEXT("conv", "me@example.com"))


class TestTrackingWithoutAParty(AllDoctypesCase):
	def _jlp(self, detector_id, antecedent, consequent):
		frappe.flags.jarvis_pattern_engine = True
		try:
			return (
				frappe.get_doc(
					{
						"doctype": JLP,
						"detector_id": detector_id,
						"pattern_key": f"{PFX}-{frappe.generate_hash(length=8)}",
						"domain": "selling",
						"pattern_statement": f"{PFX} tracking",
						"skill_draft": "- x",
						"status": "Proposed",
						"strength_band": "Medium",
						"evidence": json.dumps({"antecedent": antecedent, "consequent": consequent}),
					}
				)
				.insert(ignore_permissions=True)
				.name
			)
		finally:
			frappe.flags.jarvis_pattern_engine = False

	def test_a_row_fill_is_settled_by_its_row(self):
		wh = self.masters.wh_a
		name = self._jlp("stock-itemgroup-warehouse", "grp", wh)
		marker = {"pattern": name, "field": "items.0.warehouse", "value": wh, "strong": False}
		draft_fills.record_uses("Stock Entry", {}, [marker], None, "Administrator")
		doc = frappe._dict(
			doctype="Stock Entry", owner="Administrator", name="SE-x", items=[frappe._dict(warehouse=wh)]
		)
		draft_fills._settle(doc, {(name, "items.0.warehouse")}, None)
		self.assertEqual(frappe.db.get_value("Jarvis Pattern Use", {"pattern": name}, "outcome"), "Kept")

	def test_a_computed_value_is_forgotten_by_pattern_not_by_date(self):
		"""Quotation validity fills a different date each time: two users who
		changed it still forget the weak finding."""
		name = self._jlp("sell-quotation-validity", "org", "45")
		for user, date in (("Administrator", "2027-01-15"), ("Guest", "2027-02-01")):
			frappe.get_doc(
				{
					"doctype": "Jarvis Pattern Use",
					"user": user,
					"pattern": name,
					"ref_doctype": "Quotation",
					"field": "valid_till",
					"filled_value": date,
					"outcome": "Changed",
					"document": "QTN-x",
				}
			).insert(ignore_permissions=True, ignore_links=True)
		self.assertTrue(draft_fills._maybe_forget(name, "2027-02-01", False))
		self.assertEqual(frappe.db.get_value(JLP, name, "autofill_forgotten_value"), "45")


class TestSpecTable(FrappeTestCase):
	def test_every_spec_names_a_real_detector(self):
		from jarvis.learning import registry

		for spec_id in draft_fills.FILL_SPECS:
			self.assertTrue(registry.get_detector(draft_fills.detector_of(spec_id)), spec_id)

	def test_spec_for_tells_the_two_letterhead_parts_apart(self):
		self.assertEqual(
			draft_fills.spec_for("sell-tc-letterhead", "org:tc_name")[0], "sell-tc-letterhead:tc_name"
		)
		self.assertEqual(
			draft_fills.spec_for("sell-tc-letterhead", "org:letter_head")[0], "sell-tc-letterhead:letter_head"
		)

	def test_spec_for_tells_customer_and_supplier_tax_apart(self):
		self.assertEqual(
			draft_fills.spec_for("acct-party-tax-template", "Customer.gst_category=Registered")[0],
			"acct-party-tax-template:customer",
		)
		self.assertEqual(
			draft_fills.spec_for("acct-party-tax-template", "Supplier.gst_category=Registered")[0],
			"acct-party-tax-template:supplier",
		)

	def test_erpnext_server_override_is_expired_not_changed(self):
		from jarvis.learning.executor import _pattern_key

		terms_a = f"{PFX}-terms-override"  # settling compares text: no record is read
		# A new pattern may start Active only as the pattern engine: set the flag here,
		# never lean on an earlier test having left it on (CI orders tests differently).
		prev = frappe.flags.jarvis_pattern_engine
		frappe.flags.jarvis_pattern_engine = True
		try:
			p = frappe.get_doc(
				{
					"doctype": JLP,
					"pattern_key": _pattern_key("sell-customer-payment-terms", "Test Cust Override", None),
					"detector_id": "sell-customer-payment-terms",
					"domain": "selling",
					"pattern_statement": f"{PFX} override",
					"skill_draft": "- x",
					"status": "Active",
					"strength_band": "Medium",
					"effective_sensitivity": "A",
					"evidence": json.dumps(
						{"antecedent": "Test Cust Override", "consequent": terms_a, "k": 10, "n_units": 10}
					),
				}
			).insert(ignore_permissions=True)
		finally:
			frappe.flags.jarvis_pattern_engine = prev
		self.addCleanup(frappe.delete_doc, JLP, p.name, force=True, ignore_permissions=True)
		marker = {"pattern": p.name, "field": "payment_terms_template", "value": terms_a, "strong": False}
		draft_fills.record_uses("Sales Invoice", {}, [marker], None, "Administrator")
		doc = frappe._dict(
			doctype="Sales Invoice",
			owner="Administrator",
			name="SINV-OVERRIDE-1",
			payment_terms_template="Some ERP Override",
		)
		draft_fills._settle(
			doc,
			{(p.name, "payment_terms_template")},
			None,
			submitted_values={"payment_terms_template": terms_a},
		)
		use = frappe.db.get_value(
			"Jarvis Pattern Use", {"pattern": p.name}, ["outcome", "final_value"], as_dict=True
		)
		self.assertEqual(use.outcome, "Expired")
		self.assertEqual(use.final_value, "Some ERP Override")

	def test_row_keys(self):
		values = {"items": [{"item_code": "A"}]}
		out = draft_fills.set_key(values, "items.0.warehouse", "W")
		self.assertEqual(draft_fills.get_key(out, "items.0.warehouse"), "W")
		self.assertNotIn("warehouse", values["items"][0])  # the caller's rows are not touched
		self.assertIsNone(draft_fills.get_key(values, "items.5.warehouse"))
		self.assertEqual(draft_fills.set_key(values, "items.5.warehouse", "W"), values)


class TestAgentExampleCount(FrappeTestCase):
	"""get_creation_context shows 5 similar records, or 1 (and says how to ask for
	more) while auto-fill is on for the doctype."""

	def _ctx(self, enabled, doctype="ToDo", **kwargs):
		from jarvis.tools import get_creation_context as gcc

		with (
			mock.patch.object(draft_fills, "enabled", return_value=enabled),
			mock.patch.object(draft_fills, "supports", return_value=True),
			mock.patch.object(gcc, "_similar_records", return_value=([], "")) as similar,
		):
			out = gcc.get_creation_context(doctype, **kwargs)
		return out, similar.call_args.args[3]

	def test_five_with_autofill_off(self):
		out, limit = self._ctx(False)
		self.assertEqual(limit, 5)
		self.assertNotIn("call again with `limit`", out["note"])

	def test_one_with_autofill_on_and_the_note_says_so(self):
		out, limit = self._ctx(True)
		self.assertEqual(limit, 1)
		self.assertIn("call again with `limit`", out["note"])

	def test_an_explicit_limit_wins(self):
		out, limit = self._ctx(True, limit=4)
		self.assertEqual(limit, 4)
		self.assertNotIn("call again with `limit`", out["note"])


class TestForgetRateAndPerUserOverride(DraftFillsCase):
	"""Forgetting needs a high change rate as well as enough users; one user who
	keeps changing a value gets it offered, not filled."""

	USE = "Jarvis Pattern Use"

	def tearDown(self):
		frappe.db.delete(self.USE, {"user": ["like", f"{PFX}%"]})
		frappe.db.delete(self.USE, {"document": ["like", f"{PFX}%"]})
		for name in frappe.get_all("User", {"name": ["like", f"{PFX}%"]}, pluck="name"):
			frappe.delete_doc("User", name, force=True, ignore_permissions=True)
		super().tearDown()

	def _user(self, n):
		email = f"{PFX}-r{n}@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{"doctype": "User", "email": email, "first_name": f"dfill r{n}", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		return email

	def _use(self, pattern, outcome, user="Administrator", value=None):
		frappe.get_doc(
			{
				"doctype": self.USE,
				"user": user,
				"pattern": pattern,
				"ref_doctype": "Sales Invoice",
				"party": self.customer,
				"field": "payment_terms_template",
				"filled_value": value or self.terms_a,
				"outcome": outcome,
				"document": f"{PFX}-SINV-{frappe.generate_hash(length=6)}",
			}
		).insert(ignore_permissions=True, ignore_links=True)

	def _weak(self):
		return self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="Medium")

	def test_a_mostly_kept_pattern_is_not_forgotten(self):
		name = self._weak()
		for _n in range(10):
			self._use(name, "Kept")
		self._use(name, "Changed", self._user(1))
		self._use(name, "Changed", self._user(2))
		# 2 users changed it, but on 2 of 12 documents (17%): below FORGET_CHANGE_RATE.
		self.assertFalse(draft_fills._maybe_forget(name, self.terms_a, False))

	def test_a_mostly_changed_pattern_is_forgotten(self):
		name = self._weak()
		self._use(name, "Kept")
		self._use(name, "Changed", self._user(1))
		self._use(name, "Changed", self._user(2))
		self.assertTrue(draft_fills._maybe_forget(name, self.terms_a, False))

	def test_one_user_who_keeps_changing_it_gets_it_offered(self):
		name = self._weak()
		for _n in range(draft_fills.USER_CHANGES_TO_SUGGEST):
			self._use(name, "Changed")  # Administrator, again and again
		self.assertEqual(self._fills()["payment_terms_template"]["mode"], "suggest")
		# Only for that user: anyone else's changes are not counted.
		self.assertFalse(draft_fills._user_changed_often(name, self.terms_a, self._user(3)))

	def test_batched_counts_match_the_per_field_check(self):
		name = self._weak()
		for _n in range(draft_fills.USER_CHANGES_TO_SUGGEST):
			self._use(name, "Changed")
		self._use(name, "Kept")
		self._use(name, "Changed", value="some other value")
		for user in ("Administrator", self._user(3)):
			uses = [(v, o, n) for _p, v, o, n in draft_fills._user_use_rows([name], user)]
			for value, computed in ((self.terms_a, False), ("some other value", False), (self.terms_a, True)):
				self.assertEqual(
					draft_fills._changed_often(uses, value, computed),
					draft_fills._user_changed_often(name, value, user, computed),
					(user, value, computed),
				)

	def test_a_user_who_mostly_keeps_it_still_gets_it_filled(self):
		name = self._weak()
		for _n in range(draft_fills.USER_CHANGES_TO_SUGGEST):
			self._use(name, "Changed")
		for _n in range(draft_fills.USER_CHANGES_TO_SUGGEST + 1):
			self._use(name, "Kept")
		self.assertEqual(self._fills()["payment_terms_template"]["mode"], "auto")


class TestBatchedItemDefaults(AllDoctypesCase):
	"""``_read_item_default`` answers every item of a draft from one Item Default query."""

	def _compute(self, **values):
		values.setdefault("items", [{"item_code": "I1"}, {"item_code": "I2"}, {"item_code": "I3"}])
		compute = draft_fills._Compute("Sales Invoice", values, "Administrator", None)
		compute.company = "C"
		compute._items = {"I1": "G1", "I2": "G1", "I3": None}
		compute._item_brands = {"I1": "B1", "I2": None, "I3": "B1"}
		return compute

	def _row(self, parenttype, parent, **fields):
		return frappe._dict(
			{
				"parenttype": parenttype,
				"parent": parent,
				"default_warehouse": None,
				"selling_cost_center": None,
			}
			| fields
		)

	def test_one_query_for_every_item_and_field(self):
		rows = [self._row("Item", "I1", selling_cost_center="CC1", default_warehouse="W1")]
		compute = self._compute()
		with mock.patch.object(frappe, "get_all", return_value=rows) as get_all:
			for item in ("I1", "I2", "I3"):
				for field in ("default_warehouse", "selling_cost_center"):
					compute._read_item_default(item, field)
		self.assertEqual(get_all.call_count, 1)

	def test_item_then_item_group_then_brand(self):
		rows = [
			self._row("Item", "I1", selling_cost_center="CC-item", default_warehouse="W-item"),
			self._row("Item Group", "G1", selling_cost_center="CC-group", default_warehouse="W-group"),
			self._row("Brand", "B1", selling_cost_center="CC-brand", default_warehouse="W-brand"),
		]
		compute = self._compute()
		with mock.patch.object(frappe, "get_all", return_value=rows):
			self.assertEqual(compute._read_item_default("I1", "default_warehouse"), "W-item")
			# I2 has no row of its own: its Item Group's comes before its (missing) Brand.
			self.assertEqual(compute._read_item_default("I2", "default_warehouse"), "W-group")
			# I3 has no Item Group: the Brand answers.
			self.assertEqual(compute._read_item_default("I3", "selling_cost_center"), "CC-brand")

	def test_an_empty_field_falls_through_to_the_next_level(self):
		rows = [
			self._row("Item", "I1", selling_cost_center=None),
			self._row("Item Group", "G1", selling_cost_center="CC-group"),
		]
		# Built before the patch: __init__ looks up the default company, which can reach
		# frappe.get_all (User Permission) and must not be handed the fake Item Default rows.
		compute = self._compute()
		with mock.patch.object(frappe, "get_all", return_value=rows):
			self.assertEqual(compute._read_item_default("I1", "selling_cost_center"), "CC-group")

	def test_no_row_means_no_default(self):
		compute = self._compute()
		with mock.patch.object(frappe, "get_all", return_value=[]):
			self.assertIsNone(compute._read_item_default("I1", "default_warehouse"))


class TestHousekeepingKeepsParkedCards(DraftFillsCase):
	USE = "Jarvis Pattern Use"

	def test_a_parked_cards_fill_stays_pending(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		marker = {"pattern": name, "field": "payment_terms_template", "value": self.terms_a}
		parked_conv, gone_conv = f"{PFX}-conv-parked", f"{PFX}-conv-gone"
		old = frappe.utils.add_days(frappe.utils.now_datetime(), -2)
		for conv in (parked_conv, gone_conv):
			use = frappe.get_doc(
				{
					"doctype": self.USE,
					"user": "Administrator",
					"pattern": name,
					"ref_doctype": "Sales Invoice",
					"party": self.customer,
					"field": "payment_terms_template",
					"filled_value": self.terms_a,
					"outcome": "Pending",
					"conversation": conv,
				}
			).insert(ignore_permissions=True, ignore_links=True)
			frappe.db.set_value(self.USE, use.name, "creation", old, update_modified=False)
		card = {"pattern_fills": [marker]}
		pending = [frappe._dict(conversation=parked_conv, card=json.dumps(card))]
		real_get_all = frappe.get_all

		def get_all(doctype, *args, **kwargs):
			return pending if doctype == "Jarvis Pending Action" else real_get_all(doctype, *args, **kwargs)

		# daily_housekeeping is unscoped by design: undo whatever it touched.
		sp = "test_housekeeping_parked"
		frappe.db.savepoint(sp)
		try:
			with mock.patch.object(frappe, "get_all", side_effect=get_all):
				draft_fills.daily_housekeeping()
			outcomes = dict(
				real_get_all(
					self.USE,
					filters={"pattern": name},
					fields=["conversation", "outcome"],
					as_list=True,
				)
			)
			self.assertEqual(outcomes, {parked_conv: "Pending", gone_conv: "Expired"})
		finally:
			frappe.db.rollback(save_point=sp)

	def test_housekeeping_does_not_commit(self):
		sp = "test_housekeeping_no_commit"
		frappe.db.savepoint(sp)
		try:
			with mock.patch.object(frappe.db, "commit") as commit:
				draft_fills.daily_housekeeping()
			commit.assert_not_called()
		finally:
			frappe.db.rollback(save_point=sp)


class TestRowFillsSettleByItem(DraftFillsCase):
	USE = "Jarvis Pattern Use"

	def _settle(self, filled_rows, saved_rows):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		marker = {"pattern": name, "field": "items.0.warehouse", "value": "WH-A"}
		draft_fills.record_uses(
			"Sales Invoice", {"customer": self.customer, "items": filled_rows}, [marker], None
		)
		doc = frappe._dict(
			doctype="Sales Invoice",
			owner="Administrator",
			name=f"{PFX}-SINV-rows",
			customer=self.customer,
			items=[frappe._dict(r) for r in saved_rows],
		)
		draft_fills._settle(doc, {(name, "items.0.warehouse")}, None)
		return frappe.db.get_value(self.USE, {"pattern": name}, ["row_item", "outcome"])

	def test_a_reordered_row_is_still_kept(self):
		row_item, outcome = self._settle(
			[{"item_code": "A"}, {"item_code": "B"}],
			[{"item_code": "B", "warehouse": "WH-B"}, {"item_code": "A", "warehouse": "WH-A"}],
		)
		self.assertEqual((row_item, outcome), ("A", "Kept"))

	def test_a_deleted_row_is_expired_not_changed(self):
		_item, outcome = self._settle(
			[{"item_code": "A"}, {"item_code": "B"}], [{"item_code": "B", "warehouse": "WH-B"}]
		)
		self.assertEqual(outcome, "Expired")

	def test_a_changed_row_is_changed(self):
		_item, outcome = self._settle([{"item_code": "A"}], [{"item_code": "A", "warehouse": "WH-Z"}])
		self.assertEqual(outcome, "Changed")

	def test_a_long_value_is_tracked(self):
		"""filled_value / final_value are Small Text: a value past 140 characters
		must not fail the insert (record_uses would hide that)."""
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		long_value = "x" * 300
		marker = {"pattern": name, "field": "payment_terms_template", "value": long_value}
		draft_fills.record_uses("Sales Invoice", {"customer": self.customer}, [marker], None)
		self.assertEqual(frappe.db.get_value(self.USE, {"pattern": name}, "filled_value"), long_value)


class TestDraftFieldsFromAnotherParty(DraftFillsCase):
	"""The user changed the customer in the panel: the fill shown for the first
	customer is neither saved on the second one's invoice nor tracked."""

	def setUp(self):
		super().setUp()
		self.other = self._customer(f"{PFX}-cust-b", self.group)
		self.name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		patcher = mock.patch.object(draft_fills, "_user_text", return_value="")
		patcher.start()
		self.addCleanup(patcher.stop)

	def _create(self, customer, value, shown_pattern):
		values = {"customer": customer, "company": self.company, "payment_terms_template": value}
		shown = [{"field": "payment_terms_template", "pattern": shown_pattern, "value": self.terms_a}]
		return draft_fills.apply_draft_pattern_fields("Sales Invoice", values, shown, None, "Administrator")

	def test_the_stale_value_is_dropped_and_not_tracked(self):
		final, filled = self._create(self.other, self.terms_a, self.name)
		self.assertNotIn("payment_terms_template", final)
		self.assertEqual(filled, [])

	def test_a_value_the_user_typed_stays_but_is_not_tracked(self):
		final, filled = self._create(self.other, self.terms_b, self.name)
		self.assertEqual(final["payment_terms_template"], self.terms_b)
		self.assertEqual(filled, [])

	def test_the_same_party_still_saves_and_tracks(self):
		final, filled = self._create(self.customer, self.terms_a, self.name)
		self.assertEqual(final["payment_terms_template"], self.terms_a)
		self.assertEqual([m["pattern"] for m in filled], [self.name])

	def test_a_bare_field_name_still_works(self):
		values = {"customer": self.customer, "company": self.company, "payment_terms_template": self.terms_a}
		final, filled = draft_fills.apply_draft_pattern_fields(
			"Sales Invoice", values, ["payment_terms_template"], None, "Administrator"
		)
		self.assertEqual((final["payment_terms_template"], len(filled)), (self.terms_a, 1))


class TestTurnOnKeepsTheReviewStatus(DraftFillsCase):
	def test_turn_on_leaves_a_stale_pattern_stale_and_records_who(self):
		name = self._finding(
			"sell-customer-payment-terms", self.customer, self.terms_a, status="Stale", autofill_off=1
		)
		out = draft_fills.set_autofill(name, True)
		self.assertEqual(out["state"], "stale")
		self.assertEqual(frappe.db.get_value(JLP, name, "status"), "Stale")
		self.assertEqual(self._fills(), {})  # still not filling
		comment = frappe.get_all(
			"Comment",
			filters={"reference_doctype": JLP, "reference_name": name},
			fields=["content", "comment_email"],
		)
		self.assertEqual(len(comment), 1)
		self.assertIn("turned on", comment[0].content)
		self.assertEqual(comment[0].comment_email, "Administrator")
		frappe.db.delete("Comment", {"reference_doctype": JLP, "reference_name": name})


class TestCompanyWarehouseOnEveryErpnext(FrappeTestCase):
	"""ERPNext's last-resort row warehouse: Company.default_warehouse only where the
	installed ERPNext has it, else Stock Settings (for the same company)."""

	def _compute(self):
		with mock.patch.object(draft_fills.CopySource, "load", return_value=None):
			return draft_fills._Compute("Sales Invoice", {"company": "Co A"}, "Administrator", None)

	def _warehouse(self, company_has_field, stock_settings=None, warehouse_company="Co A"):
		real_meta_has = draft_fills._meta_has

		def meta_has(doctype, field):
			if (doctype, field) == ("Company", "default_warehouse"):
				return company_has_field
			return real_meta_has(doctype, field)

		with (
			mock.patch.object(draft_fills, "_meta_has", side_effect=meta_has),
			mock.patch.object(frappe.db, "get_single_value", return_value=stock_settings) as single,
			mock.patch.object(frappe.db, "get_value") as get_value,
		):
			get_value.side_effect = lambda doctype, name, field, **kw: (
				warehouse_company
				if doctype == "Warehouse"
				else frappe._dict(default_warehouse="Co WH", payment_terms=None, cost_center=None)
			)
			out = self._compute()._company_warehouse()
			fields_read = [c.args[2] for c in get_value.call_args_list if c.args[0] == "Company"]
		return out, single, fields_read

	def test_reads_company_default_warehouse_where_it_exists(self):
		out, single, fields_read = self._warehouse(True)
		self.assertEqual(out, "Co WH")
		single.assert_not_called()
		self.assertIn("default_warehouse", fields_read[0])

	def test_falls_back_to_stock_settings_without_the_field(self):
		out, single, fields_read = self._warehouse(False, stock_settings="SS WH")
		self.assertEqual(out, "SS WH")
		single.assert_called_once_with("Stock Settings", "default_warehouse")
		self.assertFalse(any("default_warehouse" in f for f in fields_read))

	def test_a_stock_settings_warehouse_of_another_company_is_ignored(self):
		out, _single, _fields = self._warehouse(False, stock_settings="SS WH", warehouse_company="Co B")
		self.assertIsNone(out)


class TestAutofillShipsOff(FrappeTestCase):
	def test_an_unset_switch_reads_off(self):
		with mock.patch.object(frappe.db, "get_single_value", return_value=None):
			self.assertFalse(draft_fills.autofill_switch_on())
			self.assertFalse(draft_fills.enabled())

	def test_seeded_and_field_defaults_are_off(self):
		from jarvis.learning import voice_facts

		self.assertEqual(voice_facts._SETTINGS_DEFAULTS["pattern_autofill_enabled"], 0)
		df = frappe.get_meta(SETTINGS).get_field("pattern_autofill_enabled")
		self.assertEqual(str(df.default), "0")


class TestSettleAndDeadlockEdges(DraftFillsCase):
	def test_a_kept_number_is_not_counted_as_changed(self):
		"""A filled "100.0" saved as 100 (or "100.00") is the same number."""
		self.assertTrue(draft_fills._same_saved("Timesheet", "time_logs.0.billing_rate", "100", "100.0"))
		self.assertTrue(draft_fills._same_saved("Timesheet", "time_logs.0.billing_rate", "100.00", "100.0"))
		self.assertFalse(draft_fills._same_saved("Timesheet", "time_logs.0.billing_rate", "120", "100.0"))

	def test_text_is_still_compared_as_text(self):
		self.assertFalse(draft_fills._same_saved("Sales Invoice", "payment_terms_template", "100", "100.0"))

	def test_record_uses_lets_a_deadlock_through(self):
		"""InnoDB already dropped the transaction: swallowing it would let the
		caller go on, and rolling back to a dropped savepoint would raise again."""
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		marker = {"pattern": name, "field": "payment_terms_template", "value": self.terms_a}
		with mock.patch.object(frappe, "get_doc", side_effect=frappe.QueryDeadlockError):
			with self.assertRaises(frappe.QueryDeadlockError):
				draft_fills.record_uses("Sales Invoice", {"customer": self.customer}, [marker], None)
