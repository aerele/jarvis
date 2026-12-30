"""Draft fills against the past record the agent copied from (jarvis.learning.copy_source)."""

from __future__ import annotations

from unittest import mock

import frappe

from jarvis.learning import copy_source, draft_fills
from jarvis.tests.test_draft_fills import DraftFillsCase

SOURCE = "SINV-COPY-1"
TERMS = "payment_terms_template"
OLD_DUE = "2020-01-31"


class CopiedCase(DraftFillsCase):
	def setUp(self):
		super().setUp()
		self.conv = f"conv-{frappe.generate_hash(length=8)}"
		patcher = mock.patch.object(draft_fills, "_user_text", return_value="")
		self.user_text = patcher.start()
		self.addCleanup(patcher.stop)
		self.name = self._finding("sell-customer-payment-terms", self.customer, self.terms_a)

	def _source(self, mapped=False, doctype="Sales Invoice", customer=None, **values):
		values = {"customer": customer or self.customer, **values}
		data = {"doctype": doctype, "example": values, "similar": [{"name": SOURCE}]}
		if mapped:
			data = {"doctype": doctype, "mapped": values, "mapped_from": {"source_name": SOURCE}}
		copy_source.remember(self.conv, {"ok": True, "data": data}, "Administrator")

	def _draft(self, **values):
		return {"customer": self.customer, "company": self.company, **values}

	def _fill(self, **values):
		fills = draft_fills.compute_fills("Sales Invoice", self._draft(**values), "Administrator", self.conv)
		return {f["field"]: f for f in fills}.get(TERMS)

	def _apply(self, **values):
		args = {"doctype": "Sales Invoice", "values": self._draft(**values)}
		return draft_fills.apply_to_create(args, self.conv, "Administrator")

	def _copied(self, **values):
		return draft_fills.copied_note("Sales Invoice", self._draft(**values), self.conv, "Administrator", [])


class TestDueDates(CopiedCase):
	def test_a1_a_copied_due_date_does_not_block_and_is_removed(self):
		self._source(due_date=OLD_DUE)
		args, filled, _s, _m = self._apply(due_date=OLD_DUE)
		self.assertEqual([f["field"] for f in filled], [TERMS])
		self.assertNotIn("due_date", args["values"])

	def test_a2_a_due_date_from_neither_blocks(self):
		self._source(due_date=OLD_DUE)
		self.assertIsNone(self._fill(due_date="2099-12-20"))

	def test_a2_a_copied_date_the_user_named_blocks(self):
		self._source(due_date=OLD_DUE)
		self.user_text.return_value = "make it due on 31 jan"
		self.assertIsNone(self._fill(due_date=OLD_DUE))

	def test_a4_a_copied_schedule_is_removed(self):
		self._source(payment_schedule=[{"due_date": OLD_DUE}])
		args, _f, _s, _m = self._apply(payment_schedule=[{"due_date": OLD_DUE}])
		self.assertEqual(args["values"][TERMS], self.terms_a)
		self.assertNotIn("payment_schedule", args["values"])

	def test_a5_a_chosen_schedule_blocks(self):
		self._source(payment_schedule=[{"due_date": OLD_DUE}])
		self.assertIsNone(self._fill(payment_schedule=[{"due_date": "2099-12-20"}]))

	def test_a8_a_mapped_due_date_and_terms_stay(self):
		self._source(mapped=True, due_date="2099-12-20", payment_terms_template=self.terms_b)
		self.assertIsNone(self._fill(due_date="2099-12-20"))
		self.assertIsNone(self._fill(payment_terms_template=self.terms_b))

	def test_a10_another_date_format_is_read(self):
		self._source(due_date=OLD_DUE)
		self.assertIsNone(self._fill(due_date="20/12/2099"))

	def test_matched_terms_still_drop_a_copied_due_date(self):
		self._source(due_date=OLD_DUE, payment_terms_template=self.terms_a)
		args, _f, _s, matched = self._apply(due_date=OLD_DUE, payment_terms_template=self.terms_a)
		self.assertEqual(len(matched), 1)
		self.assertNotIn("due_date", args["values"])

	def test_copied_terms_are_not_replaced_over_a_chosen_due_date(self):
		self._source(payment_terms_template=self.terms_b)
		fill = self._fill(payment_terms_template=self.terms_b, due_date="2099-12-20")
		self.assertEqual(fill["mode"], "suggest")


class TestOverride(CopiedCase):
	def test_b1_pattern_and_copy_agree(self):
		self._source(payment_terms_template=self.terms_a)
		self.assertEqual(self._fill(payment_terms_template=self.terms_a)["mode"], "matched")
		self.assertIsNone(self._copied_without_pattern_fields())

	def _copied_without_pattern_fields(self):
		values = self._draft(payment_terms_template=self.terms_a)
		fills = draft_fills.compute_fills("Sales Invoice", values, "Administrator", self.conv)
		return draft_fills.copied_note("Sales Invoice", values, self.conv, "Administrator", fills)

	def test_b2_the_pattern_replaces_a_copied_value(self):
		self._source(payment_terms_template=self.terms_b)
		args, filled, _s, _m = self._apply(payment_terms_template=self.terms_b)
		self.assertEqual(args["values"][TERMS], self.terms_a)
		self.assertEqual((filled[0]["replaces"], filled[0]["copied_from"]), (self.terms_b, SOURCE))

	def test_b4_a_copied_value_without_a_pattern_is_labelled(self):
		self._source(remarks="monthly retainer")
		note = self._copied(remarks="monthly retainer")
		self.assertEqual((note["source"], len(note["fields"])), (SOURCE, 1))

	def test_b5_a_value_from_neither_is_only_suggested(self):
		self._source()
		self.assertEqual(self._fill(payment_terms_template=self.terms_b)["mode"], "suggest")

	def test_b6_what_the_user_said_wins(self):
		self._source(payment_terms_template=self.terms_b)
		self.user_text.return_value = f"use {self.terms_b} terms".lower()
		self.assertIsNone(self._fill(payment_terms_template=self.terms_b))
		self.assertIsNone(self._copied(payment_terms_template=self.terms_b))

	def test_b6_short_forms_count_as_said(self):
		self.assertTrue(draft_fills._named("LRP Net 30", "give them net 30 please"))
		self.assertTrue(draft_fills._named("Stores - LRP", "ship from stores"))
		self.assertFalse(draft_fills._named("LRP Net 30", "internet 300 plan"))

	def test_b7_without_a_source_nothing_is_replaced(self):
		self.assertEqual(self._fill(payment_terms_template=self.terms_b)["mode"], "suggest")
		self.assertIsNone(self._copied(payment_terms_template=self.terms_b))

	def test_b8_another_customers_record_is_not_used(self):
		self._source(customer="Someone Else", payment_terms_template=self.terms_b)
		self.assertEqual(self._fill(payment_terms_template=self.terms_b)["mode"], "suggest")

	def test_b9_the_source_expires(self):
		self.assertEqual(copy_source.TTL_SECONDS, 6 * 3600)

	def test_b11_with_the_pattern_off_the_copy_is_labelled(self):
		frappe.db.set_value("Jarvis Learned Pattern", self.name, "autofill_off", 1)
		self._source(payment_terms_template=self.terms_b)
		self.assertIsNone(self._fill(payment_terms_template=self.terms_b))
		self.assertTrue(self._copied(payment_terms_template=self.terms_b))

	def test_e2_the_copied_label_stays_with_autofill_off(self):
		self._source(payment_terms_template=self.terms_b)
		with mock.patch.dict(frappe.conf, {"jarvis_draft_fills_disabled": 1}):
			self.assertTrue(self._copied(payment_terms_template=self.terms_b))

	def test_e3_a_broken_source_leaves_the_draft_alone(self):
		with mock.patch.object(copy_source.CopySource, "load", side_effect=RuntimeError):
			self.assertIsNone(self._copied(remarks="x"))


class TestRows(CopiedCase):
	def test_c2_c3_rows_match_by_item_not_position(self):
		source = copy_source.CopySource(
			SOURCE, {"items": [{"item_code": "A", "rate": 5}, {"item_code": "B", "rate": 9}]}, False
		)
		draft = {"items": [{"item_code": "B"}, {"item_code": "C"}]}
		self.assertTrue(source.has(draft, "items.0.rate", 9))
		self.assertFalse(source.has(draft, "items.0.rate", 5))
		self.assertFalse(source.has(draft, "items.1.rate", 9))


class TestTracking(CopiedCase):
	def test_d1_matched_values_are_tracked_by_the_card(self):
		_args, _f, _s, matched = self._apply(payment_terms_template=self.terms_a)
		self.assertEqual(draft_fills.card_fills({"pattern_matches": matched}), matched)

	def test_d7_old_rows_are_deleted_recent_ones_stay(self):
		marker = {"pattern": self.name, "field": TERMS, "value": self.terms_a}
		for days in (100, 25):
			draft_fills.record_uses("Sales Invoice", {}, [marker], None, "Administrator")
			row = frappe.get_last_doc("Jarvis Pattern Use", {"pattern": self.name})
			created = frappe.utils.add_days(frappe.utils.now_datetime(), -days)
			frappe.db.set_value("Jarvis Pattern Use", row.name, "creation", created, update_modified=False)
		with mock.patch.object(frappe.db, "commit"):
			draft_fills.daily_housekeeping()
		self.assertEqual(frappe.db.count("Jarvis Pattern Use", {"pattern": self.name}), 1)
