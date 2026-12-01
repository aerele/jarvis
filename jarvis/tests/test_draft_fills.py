"""Tests for ``jarvis.learning.draft_fills``: Behavioural Learning findings turned
into fills for a draft (auto vs suggest, ERP-wins, permissions, live-finding
rules, silent forgetting, admin turn-off) and the ``draft_fills_api`` endpoint.

Uses throwaway Customers / Customer Groups plus Payment Terms Templates and
Price Lists that already exist on the site (skipped if there are none).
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


class DraftFillsCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.terms_a = _first("Payment Terms Template")
		cls.terms_b = _first("Payment Terms Template", offset=1)
		cls.price_list = _first("Price List", {"selling": 1, "enabled": 1})
		cls.territory = _first("Territory")
		cls.company = _first("Company")
		if not (cls.terms_a and cls.terms_b and cls.price_list and cls.territory and cls.company):
			raise cls.skipTest(
				cls, "needs 2 Payment Terms Templates, a selling Price List, a Territory and a Company"
			)

	def setUp(self):
		frappe.set_user("Administrator")
		self._settings_before = _singles_snapshot.snapshot(SETTINGS, ("pattern_autofill_enabled",))
		frappe.db.set_single_value(SETTINGS, "pattern_autofill_enabled", 1, update_modified=False)
		self.group = self._group(f"{PFX}-group")
		self.customer = self._customer(f"{PFX}-cust", self.group)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Jarvis Pattern Use", {"party": ["like", f"{PFX}%"]})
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
					"parent_customer_group": "All Customer Groups",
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
						if detector_id in draft_fills.FILL_SPECS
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
		self.assertEqual(fill["evidence"], "19 of 20 invoices")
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

	def test_never_overwrites_a_value_in_the_draft(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		self.assertNotIn("payment_terms_template", self._fills(payment_terms_template=self.terms_b))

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
		with mock.patch.object(draft_fills, "_compute", side_effect=RuntimeError("boom")):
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
		args, filled, suggested = draft_fills.apply_to_create(original, None, "Administrator")
		self.assertEqual(args["values"]["payment_terms_template"], self.terms_a)
		self.assertNotIn("selling_price_list", args["values"])
		self.assertNotIn("payment_terms_template", original["values"])  # caller's dict untouched
		self.assertEqual([f["field"] for f in filled], ["payment_terms_template"])
		self.assertEqual([s["field"] for s in suggested], ["selling_price_list"])
		self.assertEqual(filled[0]["evidence"], "19 of 20 invoices")

	def test_no_finding_returns_the_call_unchanged(self):
		original = self._args()
		args, filled, suggested = draft_fills.apply_to_create(original, None, "Administrator")
		self.assertIs(args, original)
		self.assertEqual((filled, suggested), ([], []))

	def test_only_fields_fills_just_the_kept_fields(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		args, filled, _ = draft_fills.apply_to_create(
			self._args(), None, "Administrator", only_fields={"payment_terms_template"}
		)
		self.assertEqual(args["values"]["payment_terms_template"], self.terms_a)
		self.assertEqual([f["field"] for f in filled], ["payment_terms_template"])

	def test_only_fields_leaves_a_cleared_or_turned_off_field_blank(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		for kept in (set(), {"some_other_field"}):
			original = self._args(payment_terms_template="")
			args, filled, _ = draft_fills.apply_to_create(original, None, "Administrator", only_fields=kept)
			self.assertEqual(args["values"]["payment_terms_template"], "", kept)
			self.assertEqual(filled, [], kept)

	def test_skipped_in_file_box_conversations(self):
		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		with mock.patch.object(draft_fills, "_machine_conversation", return_value=True):
			args, filled, _ = draft_fills.apply_to_create(self._args(), "conv-x", "Administrator")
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
	USE = "Jarvis Pattern Use"

	def _park(self, pattern, strong=False, user="Administrator", value=None):
		draft_fills.record_uses(
			"Sales Invoice",
			{"customer": self.customer},
			[
				{
					"pattern": pattern,
					"field": "payment_terms_template",
					"value": value or self.terms_a,
					"strong": strong,
				}
			],
			None,
			user,
		)

	def _save(self, terms, owner="Administrator", doctype="Sales Invoice", via_jarvis=True):
		doc = frappe._dict(
			doctype=doctype,
			name=f"{PFX}-SINV-{frappe.generate_hash(length=6)}",
			owner=owner,
			customer=self.customer,
			payment_terms_template=terms,
			flags=frappe._dict(jarvis_created=via_jarvis),
		)
		draft_fills.on_document_created(doc)
		return doc.name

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

	def test_kept_value_does_not_forget(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="Medium")
		self._park(name)
		self._save(self.terms_a)
		self.assertEqual(self._outcomes(), [("Kept", self.terms_a)])
		self.assertIn("payment_terms_template", self._fills())

	def test_weak_pattern_forgotten_after_one_change(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="Medium")
		self._park(name, strong=False)
		self._save(self.terms_b)
		self.assertEqual(self._outcomes(), [("Changed", self.terms_b)])
		self.assertEqual(frappe.db.get_value(JLP, name, "autofill_forgotten_value"), self.terms_a)
		self.assertEqual(self._fills(), {})
		# Silent: the finding itself is untouched.
		self.assertEqual(frappe.db.get_value(JLP, name, "status"), "Proposed")

	def test_strong_pattern_needs_two_changes(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="High")
		self._park(name, strong=True)
		self._save(self.terms_b)
		self.assertIn("payment_terms_template", self._fills())  # one change: still filling
		self._park(name, strong=True)
		self._save(self.terms_b)
		self.assertEqual(self._fills(), {})

	def test_new_value_from_the_nightly_scan_fills_again(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="Medium")
		self._park(name)
		self._save(self.terms_b)
		self.assertEqual(self._fills(), {})
		frappe.db.set_value(
			JLP,
			name,
			"evidence",
			json.dumps({"antecedent": self.customer, "consequent": self.terms_b, "k": 9, "n_rows": 10}),
		)
		self.assertEqual(self._fills()["payment_terms_template"]["value"], self.terms_b)

	def test_another_users_document_is_not_matched(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="Medium")
		self._park(name, user="Administrator")
		self._save(self.terms_b, owner="someone-else@example.com")
		self.assertEqual(self._outcomes(), [("Pending", None)])
		self.assertIn("payment_terms_template", self._fills())

	def test_only_the_newest_card_counts(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="High")
		self._park(name, strong=True)
		self._park(name, strong=True)
		self._save(self.terms_a)
		self.assertEqual(sorted(o for o, _v in self._outcomes()), ["Expired", "Kept"])

	def test_old_unconfirmed_fill_is_not_matched(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, band="Medium")
		self._park(name)
		frappe.db.sql(
			"update `tabJarvis Pattern Use` set creation = %s where party = %s",
			(frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-25), self.customer),
		)
		self._save(self.terms_b)
		self.assertEqual(self._outcomes(), [("Pending", None)])
		draft_fills.daily_housekeeping()
		self.assertEqual(self._outcomes(), [("Expired", None)])

	def test_a_document_saved_outside_jarvis_settles_nothing(self):
		self._park(self._finding("sell-customer-payment-terms", self.customer, self.terms_a))
		self._save(self.terms_b, via_jarvis=False)  # the ERPNext form, other terms
		self.assertEqual(self._outcomes(), [("Pending", None)])

	def test_create_doc_marks_its_documents(self):
		import inspect

		from jarvis.tools import create_doc

		self.assertIn("doc.flags.jarvis_created = True", inspect.getsource(create_doc._insert_one))

	def test_settle_never_raises_into_the_save(self):
		with mock.patch.object(draft_fills, "_settle", side_effect=RuntimeError("boom")):
			draft_fills.on_document_created(frappe._dict(doctype="Sales Invoice"))

	def test_hook_is_registered(self):
		hooks = frappe.get_hooks("doc_events")
		for dt in ("Sales Invoice", "Sales Order"):
			self.assertIn("jarvis.learning.draft_fills.on_document_created", hooks[dt]["after_insert"])


class TestSkillCleanup(DraftFillsCase):
	"""Phase 4: auto-fill patterns stay out of the pushed "apply silently" skill."""

	def _approved_a(self, detector_id, antecedent, consequent):
		return self._finding(
			detector_id, antecedent, consequent, status="Approved", effective_sensitivity="A"
		)

	def _compiled_names(self):
		from jarvis.learning import compiler

		return {n for spec in compiler.compile_domain_skills().values() for n in spec["pattern_names"]}

	def test_autofill_pattern_is_left_out_of_the_skill(self):
		filled = self._approved_a("sell-group-payment-terms", self.group, self.terms_a)
		kept = self._approved_a("sell-quotation-validity", "org", "30")
		names = self._compiled_names()
		self.assertNotIn(filled, names)
		self.assertIn(kept, names)

	def test_with_autofill_off_it_stays_in_the_skill(self):
		filled = self._approved_a("sell-group-payment-terms", self.group, self.terms_a)
		frappe.db.set_single_value(SETTINGS, "pattern_autofill_enabled", 0, update_modified=False)
		self.assertIn(filled, self._compiled_names())

	def test_apply_marks_it_in_use_without_a_skill(self):
		from jarvis.learning import compiler

		filled = self._approved_a("sell-group-payment-terms", self.group, self.terms_a)
		frappe.db.set_value(JLP, filled, "materialized_skill", None)
		prev = frappe.flags.jarvis_pattern_engine
		frappe.flags.jarvis_pattern_engine = True
		try:
			self.assertGreaterEqual(compiler._finalize_autofill_handled(), 1)
		finally:
			frappe.flags.jarvis_pattern_engine = prev
		row = frappe.db.get_value(JLP, filled, ["status", "materialized_skill"], as_dict=True)
		self.assertEqual((row.status, row.materialized_skill), ("Active", None))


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
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				learned_api.list_autofill_patterns()
		finally:
			frappe.set_user("Administrator")


class TestPhase5Settings(FrappeTestCase):
	FIELDS = ("pattern_autofill_enabled", "personalise_daily_question_cap")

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

	def test_learning_questions_off_by_default(self):
		from jarvis.learning import questions

		frappe.db.sql(
			"delete from tabSingles where doctype=%s and field='personalise_daily_question_cap'", (SETTINGS,)
		)
		self.assertEqual(questions._daily_cap(), 0)

	def test_patch_turns_learning_questions_off(self):
		from jarvis.learning import questions
		from jarvis.patches import v2_35_stop_learning_questions

		frappe.db.set_single_value(SETTINGS, "personalise_daily_question_cap", 5, update_modified=False)
		v2_35_stop_learning_questions.execute()
		self.assertEqual(questions._daily_cap(), 0)


class TestSkillCandidates(DraftFillsCase):
	"""Review > Skill candidates: organisation-level, non-auto-fill findings only."""

	def _org(self, detector_id="sell-quotation-validity", status="Proposed", **kw):
		return self._finding(
			detector_id, "org", "30", status=status, effective_sensitivity="A", surfaced=1, **kw
		)

	def _names(self):
		from jarvis.chat import learned_api

		return [r["name"] for r in learned_api.list_skill_candidates()["rows"]]

	def test_only_org_level_non_autofill_findings(self):
		org = self._org()
		autofill_org = self._finding(
			"sell-group-payment-terms", self.group, self.terms_a, effective_sensitivity="A", surfaced=1
		)
		customer = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, surfaced=1)
		names = self._names()
		self.assertIn(org, names)
		self.assertNotIn(autofill_org, names)
		self.assertNotIn(customer, names)

	def test_counts_match_the_list(self):
		from jarvis.chat import learned_api

		self._org()
		self.assertEqual(learned_api.get_review_access()["pending_patterns"], len(self._names()))
		self.assertEqual(learned_api.pending_learned_count(), len(self._names()))

	def _clear_apply_slot(self):
		from jarvis.chat import learned_api

		frappe.cache().delete_value(learned_api._APPLY_PENDING_KEY)
		self.addCleanup(frappe.cache().delete_value, learned_api._APPLY_PENDING_KEY)

	def test_apply_to_skills_approves_and_schedules_one_apply(self):
		from jarvis.chat import learned_api

		self._clear_apply_slot()
		first, second = self._org(), self._org()
		with (
			mock.patch("jarvis.learning.compiler.apply_learned_skills") as apply,
			mock.patch("frappe.enqueue") as enq,
		):
			out = learned_api.apply_candidate_to_skills(first)
			learned_api.apply_candidate_to_skills(second)
		apply.assert_not_called()  # never inline: the click returns at once
		self.assertEqual(enq.call_count, 1)  # two clicks, one scheduled apply
		self.assertEqual(enq.call_args.args[0], "jarvis.chat.learned_api._apply_soon")
		self.assertTrue(out["queued"])
		for name in (first, second):
			self.assertEqual(frappe.db.get_value(JLP, name, "status"), "Approved")
			self.assertNotIn(name, self._names())

	def test_the_job_frees_the_slot_then_applies(self):
		from jarvis.chat import learned_api

		self._clear_apply_slot()
		with mock.patch("frappe.enqueue"):
			learned_api.apply_candidate_to_skills(self._org())
		with mock.patch("jarvis.learning.compiler.apply_learned_skills") as apply:
			learned_api._apply_soon(debounce_s=0)
		apply.assert_called_once()
		with mock.patch("frappe.enqueue") as enq:  # a later click schedules again
			learned_api.apply_candidate_to_skills(self._org())
		self.assertEqual(enq.call_count, 1)

	def test_reject_and_history(self):
		from jarvis.chat import learned_api

		name = self._org()
		learned_api.reject_candidate(name)
		self.assertEqual(frappe.db.get_value(JLP, name, "status"), "Rejected")
		hist = {r["name"]: r for r in learned_api.list_candidate_history()["rows"]}
		self.assertEqual(hist[name]["decision"], "Rejected")

	def test_cannot_decide_a_non_candidate(self):
		from jarvis.chat import learned_api

		customer = self._finding("sell-customer-payment-terms", self.customer, self.terms_a, surfaced=1)
		with self.assertRaises(frappe.ValidationError):
			learned_api.apply_candidate_to_skills(customer)
		with self.assertRaises(frappe.ValidationError):
			learned_api.reject_candidate(customer)

	def test_reviewer_only(self):
		from jarvis.chat import learned_api

		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				learned_api.list_skill_candidates()
		finally:
			frappe.set_user("Administrator")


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

	def test_a_draft_that_already_has_terms_gets_no_fill(self):
		from jarvis.chat import draft_fills_api

		self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		fields = [
			{"label": "Customer", "value": self.customer},
			{"label": "Payment Terms Template", "value": self.terms_b},
		]
		out = draft_fills_api.get_draft_fills(
			"Sales Order", json.dumps({"company": self.company}), json.dumps(fields)
		)
		self.assertEqual(out["fills"], [])

	def test_apply_action_hook_is_in_place(self):
		import inspect

		from jarvis.chat import actions_api

		src = inspect.getsource(actions_api.apply_action)
		self.assertIn("draft_fills.apply_to_create", src)
		self.assertIn("draft_fills.record_uses", src)
		# fills only the fields the draft showed and the user kept
		self.assertIn('a.get("pattern_fields")', src)
		self.assertIn("only_fields=", src)


class TestAutofillDescriptions(DraftFillsCase):
	def test_customer_fill_is_described(self):
		name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)
		row = next(r for r in draft_fills.autofill_overview() if r["name"] == name)
		self.assertEqual(
			row["applies_to"],
			f"When anyone creates a Sales Invoice or Sales Order for customer {self.customer}, "
			f"Payment Terms is filled with {self.terms_a}.",
		)
		self.assertIn("From pattern", row["how"])
		self.assertTrue(row["learned_from"].startswith("Learned from 19 of 20 past Sales Invoice documents"))

	def test_group_and_suggest_fills_are_described(self):
		g = self._finding("sell-group-payment-terms", self.group, self.terms_b)
		p = self._finding("sell-customer-price-list", self.customer, self.price_list)
		rows = {r["name"]: r for r in draft_fills.autofill_overview()}
		self.assertIn(f"a customer in group {self.group}", rows[g]["applies_to"])
		self.assertIn("is suggested for Price List", rows[p]["applies_to"])
		self.assertIn("never filled on its own", rows[p]["how"])


class TestLearningRunsList(FrappeTestCase):
	def test_lists_runs_for_admins_only(self):
		from jarvis.chat import learned_api

		frappe.set_user("Administrator")
		out = learned_api.list_learning_runs(5)
		self.assertIn("runs", out)
		self.assertLessEqual(len(out["runs"]), 5)
		for r in out["runs"]:
			self.assertIn(r["kind"], ("Site data", "Voice notes", "Chat habits"))
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				learned_api.list_learning_runs()
		finally:
			frappe.set_user("Administrator")
