"""Tests for Skills > Review > Skill candidates (``learned_api.list_skill_candidates``,
``apply_candidate_to_skills``, ``reject_candidate``, ``list_candidate_history``) and
the Analysis tab's Past runs list (``learned_api.list_learning_runs``).

Skill candidates are surfaced, organisation-level (sensitivity A) findings.
Customer and supplier findings are never candidates.
"""

from __future__ import annotations

import json
from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.tests._role_guard import enforced_role_guards

JLP = "Jarvis Learned Pattern"
PFX = "skillcand-test"


class TestSkillCandidates(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete(JLP, {"pattern_key": ["like", f"{PFX}%"]})
		frappe.db.commit()

	def _finding(self, detector_id, antecedent, consequent, status="Proposed", **fields):
		prev = frappe.flags.jarvis_pattern_engine
		frappe.flags.jarvis_pattern_engine = True
		try:
			doc = frappe.get_doc(
				{
					"doctype": JLP,
					"detector_id": detector_id,
					"pattern_key": f"{PFX}-{frappe.generate_hash(length=8)}",
					"domain": "selling",
					"pattern_statement": f"{PFX} {antecedent} usually {consequent}",
					"skill_draft": f"- {antecedent} -> {consequent}",
					"status": status,
					"strength_band": "High",
					"evidence": json.dumps(
						{"antecedent": antecedent, "consequent": consequent, "k": 19, "n_rows": 20}
					),
					**fields,
				}
			)
			doc.insert(ignore_permissions=True)
		finally:
			frappe.flags.jarvis_pattern_engine = prev
		return doc.name

	def _org(self, status="Proposed"):
		# A company-wide finding auto-fill does not use (auto-fill findings are
		# used on drafts instead of becoming candidates).
		return self._finding(
			"acct-je-usage",
			"Journal Entry",
			"from_template",
			status=status,
			effective_sensitivity="A",
			surfaced=1,
		)

	def _customer(self):
		return self._finding(
			"sell-customer-payment-terms",
			f"{PFX}-cust",
			"Net 30",
			effective_sensitivity="B",
			surfaced=1,
		)

	def _names(self):
		from jarvis.chat import learned_api

		return [r["name"] for r in learned_api.list_skill_candidates()["rows"]]

	def test_only_org_level_findings(self):
		org = self._org()
		customer = self._customer()
		names = self._names()
		self.assertIn(org, names)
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

		customer = self._customer()
		with self.assertRaises(frappe.ValidationError):
			learned_api.apply_candidate_to_skills(customer)
		with self.assertRaises(frappe.ValidationError):
			learned_api.reject_candidate(customer)

	def test_reviewer_only(self):
		from jarvis.chat import learned_api

		frappe.set_user("Guest")
		try:
			with enforced_role_guards(), self.assertRaises(frappe.PermissionError):
				learned_api.list_skill_candidates()
		finally:
			frappe.set_user("Administrator")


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
