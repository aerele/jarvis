"""Copy and change an Aerele stack into a site stack (STK-9).

Not run on this branch's worktree (the bench runs the test stack's checkout): run on a
throwaway test site, never on jarvis.localhost, agents.localhost or an admin site."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis.agents.stacks import api, fork, model, sharing
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_stacks import BOOK, STACK, StackCase


def _aerele(version: str = "1.2.0") -> dict:
	card = {
		"id": "aerele.finance",
		"name": "Finance",
		"description": "Receivables work. Use for overdue invoices.",
		"version": version,
		"author": "Aerele",
		"base": ">=1.0 <2",
		"needs": {"modules": ["Desk"]},
		"tools": [],
		"skills": ["payment-terms"],
		"principles": "principles.md",
		"playbooks": ["playbooks/open_todos.json"],
		"settings": [],
	}
	files = {
		"skills/payment-terms/SKILL.md": model.render_skill(
			"payment-terms", "How to explain payment terms. Use when asked.", "Explain the terms."
		),
		"principles.md": "Never post to a closed period.",
		"playbooks/open_todos.json": json.dumps(BOOK),
		model.GOLDEN: "{}\n{}\n{}\n",
	}
	return {"card": card, "files": files}


class TestFork(StackCase):
	def fork(self, source=None, stack_id="aerele.finance"):
		with _as(OWNER):
			return fork.fork(OWNER, stack_id, source=source if source is not None else _aerele())

	def test_a_copy_keeps_the_text_and_where_it_came_from(self):
		doc = self.fork()
		self.assertEqual(doc.forked_from, "aerele.finance@1.2.0")
		self.assertEqual((doc.owner, doc.status), (OWNER, sharing.DRAFT))
		self.assertTrue(doc.stack_id.startswith("site.finance"))
		self.assertEqual([r.skill_name for r in doc.skills], ["payment-terms"])
		self.assertEqual(doc.principles, "Never post to a closed period.")
		self.assertEqual(json.loads(doc.playbooks[0].playbook_json)["title"], BOOK["title"])
		self.assertEqual(json.loads(doc.lint_json), [])

	def test_the_copy_is_the_persons_own_to_change_and_publish(self):
		doc = self.fork()
		with _as(OWNER):
			api.save_stack(name=doc.name, values={"principles": "Never threaten."})
			published = api.publish_stack(doc.name)["data"]
		self.assertEqual(published["version"], "1.0.0")
		self.assertEqual(frappe.db.get_value(STACK, doc.name, "forked_from"), "aerele.finance@1.2.0")

	def test_only_a_real_aerele_stack_is_copied(self):
		site = _aerele()
		site["card"]["id"] = "site.finance"
		for source, stack_id in (
			(site, "site.finance"),
			(_aerele(), "aerele.sales"),
			(_aerele("1.2"), "aerele.finance"),
		):
			with self.subTest(stack_id=stack_id), self.assertRaises(frappe.ValidationError):
				self.fork(source, stack_id)

	def test_the_api_reads_only_what_the_site_holds(self):
		# Nothing delivers Aerele stacks yet (STK-4): the API finds none.
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api.copy_aerele_stack("aerele.finance")

	def test_a_person_cannot_claim_a_copy_source(self):
		with _as(OWNER):
			with self.assertRaises(frappe.ValidationError):
				api.save_stack(values={"stack_name": "Mine", "forked_from": "aerele.finance@1.2.0"})
			doc = frappe.get_doc(
				{"doctype": STACK, "stack_name": "Mine", "forked_from": "aerele.finance@1.2.0"}
			)
			doc.insert()
		self.assertIsNone(frappe.db.get_value(STACK, doc.name, "forked_from"))

	def test_aerele_has_a_newer_version(self):
		doc = self.fork()
		with patch.object(fork, "aerele_stack", return_value=_aerele("1.3.0")):
			self.assertEqual(fork.upstream_version(doc.forked_from), "1.3.0")
			with _as(OWNER):
				card = next(c for c in api.list_stacks()["data"] if c["name"] == doc.name)
			self.assertEqual(card["upstream_version"], "1.3.0")
		with patch.object(fork, "aerele_stack", return_value=_aerele("1.2.0")):
			self.assertIsNone(fork.upstream_version(doc.forked_from))
		self.assertIsNone(fork.upstream_version(None))
