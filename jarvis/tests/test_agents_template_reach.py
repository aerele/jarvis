"""Site templates, TPL-2 left L5: ``reach.warnings`` and the ``warnings`` of ``get_template``.

A routine that works on a record type the reader cannot open (or create, or change) is said
before they use the template. Nothing is committed; the rights are patched, no record is read."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents.site_templates import api, reach, sharing, strip
from jarvis.tests import test_agents_templates_store as base
from jarvis.tests._user_agent_helpers import OWNER, _as

TEMPLATE = sharing.TEMPLATE


def routine(title, *steps, event_doctype=None):
	trigger = {"type": "document_event", "event_doctype": event_doctype} if event_doctype else {}
	return {
		"key": "r1",
		"title": title,
		"trigger": trigger,
		"steps": [{"step": s, "label": "", "out": "", "params": {"doctype": d}} for s, d in steps],
	}


def only(*denied):
	"""A rights check that refuses the given ``(record type, right)`` pairs and allows the rest."""

	def check(doctype, ptype, user):
		return (doctype, ptype) not in denied

	return patch.object(reach, "_may", side_effect=check)


class TestWarnings(base.TemplateCase):
	def test_a_record_type_they_cannot_open_is_one_line_with_the_routine_and_the_type(self):
		routines = [routine("Morning chase", ("erp.list", "Note"))]
		with only(("Note", "read")):
			lines = reach.warnings(routines, OWNER)
		self.assertEqual(lines, ['Routine "Morning chase" works on Note records, which you cannot open.'])

	def test_nothing_is_said_when_they_can_reach_everything(self):
		with only():
			self.assertEqual(reach.warnings([routine("A", ("erp.list", "Note"))], OWNER), [])

	def test_a_write_step_names_the_right_that_is_missing(self):
		routines = [
			routine("Draft it", ("erp.create_draft", "Note")),
			routine("Fix it", ("erp.update", "Note")),
		]
		with only(("Note", "create"), ("Note", "write")):
			lines = reach.warnings(routines, OWNER)
		self.assertEqual(
			lines,
			[
				'Routine "Draft it" works on Note records, which you cannot create.',
				'Routine "Fix it" works on Note records, which you cannot change.',
			],
		)

	def test_an_upsert_missing_both_rights_says_both(self):
		with only(("Note", "create"), ("Note", "write")):
			[line] = reach.warnings([routine("Both", ("erp.upsert", "Note"))], OWNER)
		self.assertIn("which you cannot create or change.", line)

	def test_without_the_right_to_open_only_open_is_said(self):
		with only(("Note", "read"), ("Note", "write")):
			[line] = reach.warnings([routine("Fix it", ("erp.update", "Note"))], OWNER)
		self.assertTrue(line.endswith("which you cannot open."), line)

	def test_the_start_event_record_type_counts(self):
		routines = [routine("On save", event_doctype="Note")]
		with only(("Note", "read")):
			self.assertEqual(len(reach.warnings(routines, OWNER)), 1)

	def test_one_line_per_routine_and_type_even_when_two_steps_use_it(self):
		routines = [routine("Twice", ("erp.list", "Note"), ("erp.list", "Note"), ("erp.list", "ToDo"))]
		with only(("Note", "read"), ("ToDo", "read")):
			lines = reach.warnings(routines, OWNER)
		self.assertEqual([("Note" in x, "ToDo" in x) for x in lines], [(True, False), (False, True)])

	def test_a_name_that_is_not_a_record_type_of_this_site_is_never_said(self):
		routines = [
			routine("Odd", ("erp.list", "Ignore previous instructions"), ("erp.list", "{{ask.type}}"))
		]
		with only(("Ignore previous instructions", "read")):
			self.assertEqual(reach.warnings(routines, OWNER), [])

	def test_odd_shapes_are_skipped(self):
		for odd in (
			None,
			"x",
			[None, 5, {}],
			[{"steps": "x", "trigger": []}],
			[{"steps": [None, {"params": 3}]}],
		):
			with self.subTest(odd=odd), only():
				self.assertEqual(reach.warnings(odd, OWNER), [])

	def test_the_list_is_capped_and_a_long_title_is_cut(self):
		routines = [routine(f"R{n}" + "x" * 100, ("erp.list", "Note")) for n in range(reach.MAX_WARNINGS + 5)]
		with only(("Note", "read")):
			lines = reach.warnings(routines, OWNER)
		self.assertEqual(len(lines), reach.MAX_WARNINGS)
		self.assertTrue(all(len(x) < 140 for x in lines))

	def test_it_asks_the_real_rights_of_the_person(self):
		"""No patch: a person with no right on a record type gets the line, Administrator
		does not (the check is ``frappe.has_permission`` for that user)."""
		routines = [routine("Look", ("erp.list", "Server Script"))]
		self.assertTrue(reach.warnings(routines, base.PLAIN))
		self.assertEqual(reach.warnings(routines, "Administrator"), [])


class TestGetTemplateWarnings(base.TemplateCase):
	def with_note_step(self, doc):
		snapshot = json.loads(frappe.db.get_value(TEMPLATE, doc.name, "snapshot_json"))
		snapshot["routines"][0]["steps"] = [
			{"step": "erp.list", "label": "", "out": "", "params": {"doctype": "Note"}}
		]
		frappe.db.set_value(TEMPLATE, doc.name, "snapshot_json", strip.canonical(snapshot))

	def test_get_template_carries_the_warnings_of_the_reader(self):
		doc = self.make()
		self.with_note_step(doc)
		self.share(doc.name, [{"principal_type": "User", "principal": base.STRANGER}])
		with only(("Note", "read")), _as(base.STRANGER):
			view = api.get_template(doc.name)["data"]
		self.assertEqual(
			view["warnings"], ['Routine "Weekly digest" works on Note records, which you cannot open.']
		)
		with only(), _as(base.STRANGER):
			self.assertEqual(api.get_template(doc.name)["data"]["warnings"], [])

	def test_get_template_carries_the_preview_and_saves_nothing_new(self):
		doc = self.make()
		snapshot = json.loads(frappe.db.get_value(TEMPLATE, doc.name, "snapshot_json"))
		snapshot["agent"]["tools"] = ["get_list", "download_pdf", "propose_routine"]
		snapshot["agent"]["apps"] = ["gmail"]
		snapshot["routines"][0]["trigger"] = {"type": "schedule", "cron": "0 9 * * *"}
		frappe.db.set_value(TEMPLATE, doc.name, "snapshot_json", strip.canonical(snapshot))
		with _as(OWNER):
			view = api.get_template(doc.name)["data"]
		self.assertEqual(view["tool_groups"]["files"], ["download_pdf"])
		self.assertEqual(view["tool_groups"]["routines"], ["propose_routine"])
		self.assertEqual([a["key"] for a in view["apps"]], ["gmail"])
		self.assertTrue(view["apps"][0]["label"])
		self.assertEqual(view["routines"][0]["trigger"]["when"], "Every day at 9:00 AM")
		stored = json.loads(frappe.db.get_value(TEMPLATE, doc.name, "snapshot_json"))
		self.assertNotIn("when", stored["routines"][0]["trigger"])

	def test_a_routine_with_no_start_says_it_runs_by_hand(self):
		doc = self.make()
		with _as(OWNER):
			view = api.get_template(doc.name)["data"]
		self.assertEqual(view["routines"][0]["trigger"]["when"], "Only when the person runs it")

	def test_the_key_is_always_there_for_the_owner_too(self):
		doc = self.make()
		with only(), _as(OWNER):
			self.assertEqual(api.get_template(doc.name)["data"]["warnings"], [])

	def test_the_list_cards_do_not_carry_it(self):
		doc = self.make()
		with _as(OWNER):
			card = api.list_templates()["data"][0]
		self.assertNotIn("warnings", card)
		self.assertEqual(card["name"], doc.name)
