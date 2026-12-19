"""Stacks picked at agent creation from the record types of the work, and the ``doctypes`` card key.

Run on a throwaway test site only, never on jarvis.localhost, agents.localhost or an admin site."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frappe

from jarvis.agents import content_bundle
from jarvis.agents.creation import create, engine
from jarvis.agents.stacks import aerele, lint, model, pins
from jarvis.tests._user_agent_helpers import OWNER, _as
from jarvis.tests.test_agents_creation_engine import CreationCase
from jarvis.tests.test_agents_stacks_aerele import write_stack
from jarvis.tests.test_agents_stacks_lint import _ctx, _rules, _stack


def add_stack(root: Path, name: str, doctypes) -> None:
	"""One valid Aerele stack ``aerele.<name>`` under ``root`` that covers ``doctypes`` (None: no key)."""
	staging = Path(tempfile.mkdtemp())
	folder = write_stack(staging)
	card = json.loads((folder / "stack.json").read_text())
	card.update({"id": f"aerele.{name}", "name": name.title()})
	if doctypes is not None:
		card["doctypes"] = doctypes
	card["cost"] = model.cost_of(model.from_folder(folder) | {"card": card})  # the cost follows the name
	(folder / "stack.json").write_text(json.dumps(card), encoding="utf-8")
	(root / "stacks").mkdir(parents=True, exist_ok=True)
	shutil.move(str(folder), str(root / "stacks" / name))
	shutil.rmtree(staging, ignore_errors=True)


class TestDoctypesKey(unittest.TestCase):
	def test_a_bad_doctypes_value_is_refused_and_a_missing_record_type_warns(self):
		"""A typo in the map would silently never pick the stack: it has to fail the lint."""
		stack = _stack()
		stack["card"]["doctypes"] = ["Sales Invoice"]
		self.assertEqual(lint.lint(stack, _ctx()).as_list(), [])
		for bad in ("Sales Invoice", ["Sales Invoice", "Sales Invoice"], ["Sales Invoice", ""], [3]):
			stack["card"]["doctypes"] = bad
			self.assertTrue(_rules(lint.lint(stack, _ctx()), "L1", "error"), bad)
		stack["card"]["doctypes"] = ["Sales Invoice", "No Such Type"]
		result = lint.lint(stack, _ctx())
		self.assertTrue(any("No Such Type" in m for m in _rules(result, "L4", "warning")))
		self.assertFalse(_rules(result, "L1", "warning"))  # the key itself is known


class PickCase(CreationCase):
	def setUp(self):
		super().setUp()
		if not frappe.db.exists("DocType", "Sales Invoice"):
			self.skipTest("ERPNext is not installed")
		frappe.db.delete(pins.PIN)
		self.root = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
		aerele._scan.cache_clear()
		self.addCleanup(aerele._scan.cache_clear)

		def stacks_dir():
			folder = self.root / content_bundle.STACKS_FOLDER
			return folder if folder.is_dir() else None

		for p in (
			patch("jarvis.agents.content_bundle.stacks_dir", side_effect=stacks_dir),
			patch("jarvis.agents.stacks.env.site_names", return_value=[]),
		):
			p.start()
			self.addCleanup(p.stop)

	def pinned(self, agent: str) -> list[str]:
		return sorted(p.stack_id for p in pins.pins_by_agent([agent]).get(agent, []))


class TestPickAtCreate(PickCase):
	def test_a_sales_invoice_part_pins_receivables_and_not_stock(self):
		"""The pick follows the record types: an unrelated stack must not come along."""
		add_stack(self.root, "receivables", ["Sales Invoice", "Payment Entry"])
		add_stack(self.root, "stock", ["Item", "Stock Entry"])
		setup, _part = self.ready_setup(doctype="Sales Invoice", key="sales_invoice", title="Sales invoices")
		with _as(OWNER):
			self.assertEqual(
				engine.planned_stacks(frappe.get_doc(engine.SETUP, setup.name)),
				[{"name": "aerele.receivables", "title": "Receivables"}],
			)
			out = create.create(setup.name)
		self.assertTrue(out["created"], out)
		self.assertEqual(self.pinned(out["agent"]), ["aerele.receivables"])

	def test_a_record_type_in_no_stack_pins_nothing_and_create_still_works(self):
		"""A site-only record type must never block Create."""
		add_stack(self.root, "receivables", ["Sales Invoice"])
		add_stack(self.root, "nokey", None)  # no doctypes key: never auto-picked
		setup, _part = self.ready_setup()  # Journal Entry
		with _as(OWNER):
			self.assertEqual(engine.planned_stacks(frappe.get_doc(engine.SETUP, setup.name)), [])
			out = create.create(setup.name)
		self.assertTrue(out["created"], out)
		self.assertEqual(self.pinned(out["agent"]), [])

	def test_stacks_the_agent_already_has_are_not_doubled_and_the_cap_holds(self):
		"""Template stacks stay; picked ones fill only the room left under the 6 stack cap."""
		names = [f"dom{n}" for n in range(7)]
		for name in names:
			add_stack(self.root, name, ["Sales Invoice"])
		agent = self.make_agent(OWNER, enabled=1)
		for name in names[:2]:  # as a template would have pinned them
			pins.add(OWNER, agent.name, f"aerele.{name}")
		part = frappe._dict(doctype_name="Sales Invoice")
		with _as(OWNER):
			self.assertEqual(create.pick_stacks(OWNER, agent.name, [part]), pins.MAX_PINS - 2)
			self.assertEqual(create.pick_stacks(OWNER, agent.name, [part]), 0)
		got = self.pinned(agent.name)
		self.assertEqual(len(got), pins.MAX_PINS)
		self.assertEqual(len(set(got)), len(got))
		self.assertTrue({"aerele.dom0", "aerele.dom1"} <= set(got))
