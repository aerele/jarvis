"""Aerele stacks on a site (STK-4): read-only, pinnable and versioned, from a local folder; and
the base skills read from the base folder with a fallback to the app's copy.

Not run on this branch's worktree (the bench runs the test stack's checkout): run on a
throwaway test site, never on jarvis.localhost, agents.localhost or an admin site."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frappe

from jarvis.agents import base_skills, content_bundle
from jarvis.agents.stacks import aerele, api, auto_update, env, fork, lint, model, pins, store
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_stack_pins import PinCase
from jarvis.tests.test_agents_stacks import BOOK

ID = "aerele.finance"


def write_stack(
	root: Path,
	version: str = "1.0.0",
	rule: str = "Never post to a closed period.",
	golden: int = 3,
	name: str = "finance",
	settings: list | None = None,
):
	"""One valid Aerele stack folder under ``root/stacks/<name>`` (a repo checkout in small);
	its id is ``aerele.<name>``."""
	folder = root / "stacks" / name
	(folder / "skills" / "payment-terms").mkdir(parents=True, exist_ok=True)
	(folder / "playbooks").mkdir(exist_ok=True)
	(folder / "evals").mkdir(exist_ok=True)
	(folder / "skills" / "payment-terms" / "SKILL.md").write_text(
		model.render_skill(
			"payment-terms", "How to explain payment terms. Use when asked.", "Explain the terms."
		),
		encoding="utf-8",
	)
	(folder / "principles.md").write_text(rule, encoding="utf-8")
	(folder / "playbooks" / "open_todos.json").write_text(json.dumps(BOOK), encoding="utf-8")
	(folder / "evals" / "golden.jsonl").write_text("{}\n" * golden, encoding="utf-8")
	card = {
		"id": f"aerele.{name}",
		"name": name.title(),
		"description": "Receivables work. Use for overdue invoices.",
		"version": version,
		"author": "Aerele",
		"base": ">=1.0 <2",
		"needs": {"modules": ["Desk"]},
		"tools": [],
		"skills": ["payment-terms"],
		"principles": "principles.md",
		"playbooks": ["playbooks/open_todos.json"],
		"settings": settings or [],
	}
	card["cost"] = model.cost_of(model.from_folder(folder) | {"card": card})
	(folder / "stack.json").write_text(json.dumps(card), encoding="utf-8")
	return folder


class AereleCase(PinCase):
	def setUp(self):
		super().setUp()
		self.root = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
		aerele._scan.cache_clear()
		self.addCleanup(aerele._scan.cache_clear)
		self.use_folder(self.root)

	def use_folder(self, root):
		def stacks_dir():
			folder = Path(root) / content_bundle.STACKS_FOLDER
			return folder if folder.is_dir() else None

		self._start(patch("jarvis.agents.content_bundle.stacks_dir", side_effect=stacks_dir))

	def listed(self, user=OWNER):
		with _as(user):
			return {c["stack_id"]: c for c in api.list_stacks()["data"]}


class TestAereleStacks(AereleCase):
	def test_an_aerele_stack_is_listed_read_only(self):
		write_stack(self.root)
		card = self.listed()[ID]
		self.assertEqual(
			(card["name"], card["version"], card["mine"], card["aerele"]), (ID, "1.0.0", False, True)
		)
		self.assertEqual((card["owner"], card["status"]), (aerele.OWNER, "Published"))
		self.assertEqual(card["skill_count"], 1)
		self.assertNotIn("unavailable", card)
		with _as(OTHER):
			shown = api.get_stack(ID)["data"]
		self.assertEqual([s["name"] for s in shown["skills"]], ["payment-terms"])

	def test_nobody_edits_shares_publishes_or_deletes_it(self):
		write_stack(self.root)
		self.listed()
		for user in (OWNER, "Administrator"):
			with _as(user):
				for call in (
					lambda: api.save_stack(ID, {"description": "mine now"}),
					lambda: api.delete_stack(ID),
					lambda: api.publish_stack(ID),
					lambda: api.set_stack_access(ID, "Shared", []),
				):
					with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
						call()

	def test_no_folder_means_no_aerele_stacks(self):
		self.use_folder(self.root / "not-there")
		self.assertEqual(self.listed(), {})

	def test_a_stack_with_a_lint_error_or_a_wrong_folder_name_is_not_offered(self):
		write_stack(self.root, golden=1)  # an Aerele stack needs 3 test cases
		self.assertEqual(self.listed(), {})
		aerele._scan.cache_clear()
		write_stack(self.root)
		(self.root / "stacks" / "finance").rename(self.root / "stacks" / "other")
		self.assertEqual(self.listed(), {})

	def test_a_stack_whose_app_is_missing_is_listed_as_unavailable_with_the_reason(self):
		folder = write_stack(self.root)
		card = json.loads((folder / "stack.json").read_text())
		card["needs"]["apps"] = ["no_such_app"]
		(folder / "stack.json").write_text(json.dumps(card))
		listed = self.listed()
		self.assertEqual(list(listed), [ID])
		self.assertIn("no_such_app", listed[ID]["unavailable"])
		self.assertEqual(listed[ID]["apps"], ["no_such_app"])

	def test_an_agent_pins_it_and_gets_its_skills_and_rules(self):
		write_stack(self.root)
		agent = self.agent()
		data = self.add(agent, frappe._dict(name=ID))
		pin = data[0]
		self.assertEqual(
			(pin["stack"], pin["version"], pin["state"], pin["aerele"]), (ID, "1.0.0", "ok", True)
		)
		self.assertEqual([s["slug"] for s in pin["skills"]], ["stk-aerelefinance-payment-terms"])
		got = pins.delivery([{"name": agent.name, "owner": OWNER}])[agent.name]
		self.assertEqual([s["name"] for s in got["stacks"]], ["Finance"])
		self.assertEqual(got["principles"], [("Finance", "Never post to a closed period.")])

	def test_a_newer_version_has_no_accept_and_is_taken_by_the_auto_update(self):
		write_stack(self.root)
		agent = self.agent()
		self.add(agent, frappe._dict(name=ID))
		write_stack(self.root, version="2.0.0", rule="Never post to a closed period or a locked account.")
		pin = pins.view(agent.name, OWNER)[0]
		self.assertEqual((pin["version"], pin["update_available"]), ("1.0.0", False))
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api.change_agent_stack(agent.name, ID, "latest")  # no Accept for an Aerele stack
		frappe.db.set_value(DOCTYPE, agent.name, "sync_status", "Synced")
		self.assertEqual(auto_update.run()["moved"], 1)  # a major version too
		pin = pins.view(agent.name, OWNER)[0]
		self.assertEqual((pin["version"], pin["update_available"]), ("2.0.0", False))
		got = pins.delivery([{"name": agent.name, "owner": OWNER}])[agent.name]
		self.assertEqual(got["stacks"], [{"name": "Finance", "version": "2.0.0"}])
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "sync_status"), "Pending")

	def test_a_broken_new_version_leaves_agents_on_the_old_one_and_logs_once(self):
		write_stack(self.root)
		agent = self.agent()
		self.add(agent, frappe._dict(name=ID))
		write_stack(self.root, version="1.1.0", golden=1)  # lint error: too few test cases
		with patch("jarvis.agents.stacks.auto_update.frappe.logger") as logger:
			self.assertEqual(auto_update.run()["moved"], 0)
			auto_update.run()
		self.assertEqual(pins.view(agent.name, OWNER)[0]["version"], "1.0.0")
		lines = [c.args[0] for c in logger.return_value.warning.call_args_list]
		self.assertEqual(len([x for x in lines if "agents stay" in x]), 1)

	def test_a_new_version_that_needs_a_missing_app_is_not_taken(self):
		folder = write_stack(self.root)
		agent = self.agent()
		self.add(agent, frappe._dict(name=ID))
		card = json.loads((folder / "stack.json").read_text())
		card.update(version="1.1.0")
		card["needs"]["apps"] = ["no_such_app"]
		(folder / "stack.json").write_text(json.dumps(card))
		self.assertEqual(auto_update.run()["moved"], 0)
		self.assertEqual(pins.view(agent.name, OWNER)[0]["version"], "1.0.0")

	def test_the_scheduled_check_is_idempotent_and_registered(self):
		from jarvis import hooks

		write_stack(self.root)
		agent = self.agent()
		self.add(agent, frappe._dict(name=ID))
		write_stack(self.root, version="1.0.1")
		self.assertEqual(auto_update.run()["moved"], 1)
		frappe.db.set_value(DOCTYPE, agent.name, "sync_status", "Synced")
		self.assertEqual(auto_update.run(), {"moved": 0, "stacks": [], "base": False})
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "sync_status"), "Synced")
		self.assertIn("jarvis.agents.stacks.auto_update.run", hooks.scheduler_events["hourly"])
		self.assertIn("jarvis.agents.stacks.auto_update.after_migrate", hooks.after_migrate)

	def test_a_site_stack_pin_is_not_moved_by_the_auto_update(self):
		agent, stack = self.agent(), self.shared_stack()
		self.add(agent, stack)
		self.assertEqual(auto_update.run()["moved"], 0)

	def test_a_changed_base_marks_every_enabled_agent_for_a_push(self):
		agent = self.agent()
		frappe.db.set_default(auto_update.BASE_KEY, "old")
		frappe.db.set_value(DOCTYPE, agent.name, "sync_status", "Synced")
		self.assertTrue(auto_update.run()["base"])
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "sync_status"), "Pending")
		self.assertFalse(auto_update.run()["base"])

	def test_a_pin_keeps_working_when_the_folder_goes_away(self):
		write_stack(self.root)
		agent = self.agent()
		self.add(agent, frappe._dict(name=ID))
		self.use_folder(self.root / "gone")
		pin = pins.view(agent.name, OWNER)[0]
		self.assertEqual((pin["state"], pin["update_available"]), ("ok", False))
		self.assertIn(agent.name, pins.delivery([{"name": agent.name, "owner": OWNER}]))

	def test_an_aerele_and_a_site_stack_with_the_same_names_get_different_slugs(self):
		write_stack(self.root)
		agent = self.agent()
		site = self.make(OWNER, stack_name="Finance")  # site.finance, skill payment-terms below
		with _as(OWNER):
			store.save(
				OWNER,
				{"skills": [{"name": "payment-terms", "description": "Terms. Use when asked.", "body": "x"}]},
				site.name,
			)
		self.publish(site.name)
		self.add(agent, frappe._dict(name=ID))
		data = self.add(agent, site)
		slugs = sorted(s["slug"] for pin in data for s in pin["skills"])
		self.assertEqual(slugs, ["stk-aerelefinance-payment-terms", "stk-finance-payment-terms"])
		got = pins.delivery([{"name": agent.name, "owner": OWNER}])[agent.name]
		self.assertEqual(got["left_out"], [])
		self.assertEqual(len(got["sources"]), 2)

	def test_a_person_cannot_make_a_site_stack_that_maps_to_an_aerele_slug(self):
		for name in ("aerele.finance", "Aerele Finance", "aerele-finance", "aerelefinance"):
			doc = self.make(OWNER, stack_name=name)
			with self.subTest(name=name):
				self.assertTrue(doc.stack_id.startswith("site."), doc.stack_id)
				self.assertFalse(model.stack_key(doc.stack_id).startswith("aerele"), doc.stack_id)
		with _as(OWNER), self.assertRaises(frappe.PermissionError):
			store.save(OWNER, {"stack_name": "x"}, ID)

	def test_copy_and_change_comes_from_the_folder(self):
		write_stack(self.root)
		with _as(OWNER):
			doc = fork.fork(OWNER, ID)
		self.assertEqual(doc.forked_from, f"{ID}@1.0.0")
		write_stack(self.root, version="1.1.0")
		self.assertEqual(fork.upstream_version(doc.forked_from), "1.1.0")


class TestEveryShippedStack(unittest.TestCase):
	"""The checker CI runs, on every stack the configured folder ships, with this site's real
	tools and steps. Skipped on a site with no folder (app CI on a fresh site)."""

	def test_every_shipped_stack_passes_strict(self):
		folder = content_bundle.stacks_dir()
		if folder is None:
			self.skipTest("no jarvis_agent_stacks_path / jarvis_agent_content_path on this site")
		ctx = env.site_context(kind=model.AERELE, private_names=False)
		stacks = sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.startswith("."))
		self.assertTrue(stacks)
		for path in stacks:
			result = lint.lint(model.from_folder(path), ctx)
			with self.subTest(stack=path.name):
				self.assertEqual([f.as_dict() for f in result.findings], [])
		aerele._scan.cache_clear()
		self.assertEqual(sorted(a.split(".", 1)[1] for a in aerele.available()), [p.name for p in stacks])


class TestBaseFromBundle(unittest.TestCase):
	def setUp(self):
		self.root = Path(tempfile.mkdtemp())
		self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
		self.repo = self.root / content_bundle.BASE_REPO
		shutil.copytree(base_skills.DIR, self.repo / "skills", ignore=shutil.ignore_patterns("__*"))
		self.write_card("1.0.1")
		self.conf = patch.dict(frappe.conf, {content_bundle.CONF_ROOT: str(self.root)})
		self.conf.start()
		self.addCleanup(self.conf.stop)

	def write_card(self, version, order=None):
		order = order or list(base_skills.ORDER)
		(self.repo / "base.json").write_text(json.dumps({"id": "base", "version": version, "order": order}))

	def test_the_bundle_is_read_when_present(self):
		path = self.repo / "skills" / "missing-facts" / "SKILL.md"
		path.write_text(path.read_text().replace("# Missing facts", "# Missing facts (bundle)"))
		skills = {s.name: s for s in base_skills.load()}
		self.assertIn("(bundle)", skills["missing-facts"].body)
		self.assertEqual(base_skills.source(), ("bundle", "1.0.1"))
		self.assertEqual(tuple(skills), base_skills.ORDER)

	def test_a_broken_bundle_falls_back_to_the_apps_copy_whole(self):
		(self.repo / "skills" / "drafting" / "SKILL.md").write_text("no front matter here")
		self.assertEqual(base_skills.source(), ("app", None))
		self.assertEqual(base_skills.load(), base_skills._load_app())

	def test_a_card_that_disagrees_with_the_folders_falls_back(self):
		self.write_card("1.0.1", order=["missing-facts"])
		self.assertEqual(base_skills.source(), ("app", None))

	def test_no_folder_means_the_apps_copy(self):
		self.conf.stop()
		with patch.dict(frappe.conf, {content_bundle.CONF_ROOT: str(self.root / "nowhere")}):
			self.assertEqual(base_skills.source(), ("app", None))
			self.assertEqual(base_skills.load(), base_skills._load_app())
		self.conf.start()
