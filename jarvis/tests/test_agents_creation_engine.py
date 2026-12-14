"""Agent creation flow (B1-B6): privacy of setups and work parts, the hard gate, create, go live."""

from __future__ import annotations

import json

import frappe
from frappe.utils import add_days, now_datetime

from jarvis.agents import api_agents, guided_test
from jarvis.agents.creation import create, engine, gate
from jarvis.jarvis.doctype.jarvis_agent_setup import jarvis_agent_setup
from jarvis.jarvis.doctype.jarvis_work_part import jarvis_work_part
from jarvis.jarvis.doctype.jarvis_work_profile import jarvis_work_profile
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as
from jarvis.tests.test_part3_security import _ensure_user

SETUP = engine.SETUP
PART = engine.PART
PROFILE = engine.PROFILE
ADMIN = "ac-sysmgr@example.com"
KEY = "Draft|Submit|Submitted"


def _make_part(person: str, may: str = "prepare", approver: str = "boss@example.com", **values):
	doc = frappe.get_doc(
		{
			"doctype": PART,
			"person": person,
			"kind": values.pop("kind", "personal"),
			"title": values.pop("title", "Journal entries"),
			"part_key": values.pop("key", "journal_entry"),
			"doctype_name": "Journal Entry",
			"status": "confirmed",
			"evidence_json": values.pop("evidence_json", json.dumps({"made": 3})),
			"transitions": [
				{
					"transition_key": KEY,
					"state": "Draft",
					"action": "Submit",
					"next_state": "Submitted",
					"agent_may": may,
					"approver": approver,
					"readiness": "ready",
				}
			],
			**values,
		}
	)
	doc.flags.ignore_permissions = True
	return doc.insert()


def _make_setup(person: str, parts: list, **values):
	doc = frappe.get_doc(
		{
			"doctype": SETUP,
			"owner_user": person,
			"door": "page",
			"step": 1,
			"status": "open",
			"work_parts": [{"work_part": p.name, "included": 1} for p in parts],
			**values,
		}
	)
	doc.flags.ignore_permissions = True
	return doc.insert()


class CreationCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		if not frappe.db.exists("DocType", "Journal Entry"):
			self.skipTest("ERPNext is not installed: Journal Entry is the submittable DocType used here")
		_ensure_user(ADMIN, ["Jarvis User", "System Manager"])
		for doctype in (SETUP, PART, PROFILE):
			frappe.db.delete(doctype)
		self.addCleanup(frappe.set_user, "Administrator")

	def ready_setup(self, person: str = OWNER, **part_values):
		"""A setup that passes every HARD check; each test then breaks one thing."""
		part = _make_part(person, **part_values)
		setup = _make_setup(
			person,
			[part],
			identity_json=json.dumps({"agent_name": "Journal helper"}),
			answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
			dry_run_json=json.dumps({"parts": {part.name: {"verdict": "right"}}}),
		)
		return setup, part

	def gate_items(self, setup, person: str = OWNER) -> dict:
		with _as(person):
			result = gate.check(frappe.get_doc(SETUP, setup.name))
		return {i["id"]: i["ok"] for i in result["hard"]} | {"passed": result["passed"]}


class TestPrivacy(CreationCase):
	def test_another_person_cannot_load_view_or_take_a_work_part(self):
		"""A guessed setup or part name must never open a colleague's day, answers or evidence."""
		setup, part = self.ready_setup(OWNER)
		with _as(OTHER):
			with self.assertRaises(frappe.PermissionError):
				engine.load(setup.name)
			with self.assertRaises(frappe.PermissionError):
				engine.view(setup.name)
			with self.assertRaises(frappe.PermissionError):
				engine.own_part(part.name)
		with _as(OWNER):
			self.assertEqual(engine.load(setup.name).name, setup.name)
			self.assertEqual(engine.own_part(part.name).name, part.name)

	def test_list_conditions_hide_other_peoples_rows_from_a_system_manager(self):
		"""System Manager must not list another person's setup, work part or work profile."""
		setup, part = self.ready_setup(OWNER)
		mine = _make_part(ADMIN, key="mine", title="Mine")
		my_setup = _make_setup(ADMIN, [mine])
		profile = frappe.get_doc({"doctype": PROFILE, "user": OWNER, "org_json": "{}", "activity_json": "{}"})
		profile.flags.ignore_permissions = True
		profile.insert()
		with _as(ADMIN):
			self.assertEqual(
				set(frappe.get_list(PART, pluck="name", limit_page_length=0)) & {part.name, mine.name}, {mine.name}
			)
			self.assertEqual(
				set(frappe.get_list(SETUP, pluck="name", limit_page_length=0)) & {setup.name, my_setup.name},
				{my_setup.name},
			)
			self.assertNotIn(profile.name, frappe.get_list(PROFILE, pluck="name", limit_page_length=0))
		# the three conditions are the gate; Administrator is exempt
		for module, field in (
			(jarvis_work_part, "person"),
			(jarvis_agent_setup, "owner_user"),
			(jarvis_work_profile, "user"),
		):
			self.assertIn(field, module.get_permission_query_conditions(ADMIN))
			self.assertEqual(module.get_permission_query_conditions("Administrator"), "")


class TestWorkPartLinks(CreationCase):
	def link(self, part_name: str, **agent_values):
		agent = self.make_agent(OWNER, **agent_values)
		doc = frappe.get_doc(DOCTYPE, agent.name)
		doc.append("work_parts", {"work_part": part_name})
		return doc

	def test_shared_agent_refuses_a_personal_work_part(self):
		"""A shared agent would leak one person's facts to everyone it is shared with."""
		part = _make_part(OWNER)
		doc = self.link(part.name, visibility="Shared")
		with _as(OWNER), self.assertRaisesRegex(frappe.ValidationError, "shared agent can only use generic"):
			doc.save()

	def test_shared_agent_accepts_a_generic_work_part(self):
		"""The refusal above is about the kind, not about every link on a shared agent."""
		part = _make_part(OWNER, approver="", kind="generic", evidence_json="{}")
		doc = self.link(part.name, visibility="Shared")
		with _as(OWNER):
			doc.save()
		self.assertEqual([r.work_part for r in doc.work_parts], [part.name])

	def test_private_agent_refuses_another_persons_work_part(self):
		"""An agent links only its owner's own work parts."""
		part = _make_part(OTHER)
		doc = self.link(part.name)
		with _as(OWNER), self.assertRaisesRegex(frappe.ValidationError, "only add your own"):
			doc.save()

	def test_missing_work_part_is_refused(self):
		"""A dangling name is refused, not skipped."""
		doc = self.link("no-such-part")
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_generic_part_with_a_who_fails_validation(self):
		"""A generic part is person-free: a named doer would leak a person onto a shared agent."""
		with self.assertRaisesRegex(frappe.ValidationError, "generic work part cannot name"):
			part = _make_part(OWNER, approver="", kind="generic", evidence_json="{}")
			part.transitions[0].who = "Asha"
			part.save()


class TestGateHard(CreationCase):
	def test_all_set_passes(self):
		"""The baseline every failing case below is a single change away from."""
		setup, _part = self.ready_setup()
		self.assertTrue(self.gate_items(setup)["passed"])

	def test_g1_fails_when_every_step_is_never(self):
		"""An agent that may do nothing must not be created."""
		setup, _part = self.ready_setup(may="never", approver="")
		items = self.gate_items(setup)
		self.assertFalse(items["G1"])
		self.assertFalse(items["passed"])

	def test_g6_fails_until_never_dos_are_confirmed(self):
		"""Never-dos she has not confirmed are a guess about her limits."""
		setup, _part = self.ready_setup()
		setup.answers_json = json.dumps({"never": ["Never pay"], "never_confirmed": False})
		setup.save()
		items = self.gate_items(setup)
		self.assertFalse(items["G6"])
		self.assertFalse(items["passed"])

	def test_g7_fails_for_a_prepare_step_without_approver(self):
		"""Prepared work with nobody to approve it would land unchecked."""
		setup, _part = self.ready_setup(approver="")
		items = self.gate_items(setup)
		self.assertFalse(items["G7"])
		self.assertFalse(items["passed"])

	def test_g11_fails_without_a_right_dry_run_verdict(self):
		"""A preparing part never rehearsed must not go into an agent."""
		setup, _part = self.ready_setup()
		setup.dry_run_json = "{}"
		setup.save()
		items = self.gate_items(setup)
		self.assertFalse(items["G11"])
		self.assertFalse(items["passed"])


class TestCreate(CreationCase):
	def test_failing_gate_makes_no_agent_and_marks_the_setup(self):
		"""A failed gate must leave no half-made agent; the setup says gate_failed."""
		setup, _part = self.ready_setup()
		setup.dry_run_json = "{}"
		setup.save()
		with _as(OWNER):
			out = create.create(setup.name)
		self.assertFalse(out["created"])
		self.assertEqual(frappe.db.count(DOCTYPE, {"owner": OWNER}), 0)
		self.assertEqual(frappe.db.get_value(SETUP, setup.name, "status"), "gate_failed")

	def test_passing_gate_makes_an_owned_draft_agent_linking_the_parts(self):
		"""The agent is the person's own draft and LINKS her work parts (never copies them)."""
		setup, part = self.ready_setup()
		with _as(OWNER):
			out = create.create(setup.name)
		self.assertTrue(out["created"])
		agent = frappe.get_doc(DOCTYPE, out["agent"])
		self.assertEqual(agent.owner, OWNER)
		self.assertEqual(agent.agent_name, "Journal helper")
		self.assertEqual(agent.is_draft, 1)
		self.assertEqual([r.work_part for r in agent.work_parts], [part.name])
		self.assertEqual(frappe.db.count(PART, {"person": OWNER}), 1)
		self.assertEqual(frappe.db.get_value(SETUP, setup.name, "status"), "created")
		self.assertEqual(frappe.db.get_value(SETUP, setup.name, "agent"), agent.name)


class TestTakeLive(CreationCase):
	def draft(self, verdicts: list[str]):
		tests = [{"question": f"q{n}", "expect": f"a{n}"} for n in range(4)]
		agent = self.make_agent(OWNER, is_draft=1, test_questions=json.dumps(tests))
		value = frappe.db.get_value(DOCTYPE, agent.name, "test_questions")
		for index, verdict in enumerate(verdicts):
			value = guided_test.mark(value, index, verdict)
		frappe.db.set_value(DOCTYPE, agent.name, "test_questions", value)
		return agent.name

	def test_go_live_needs_three_right_and_none_wrong(self):
		"""A draft nobody tried must not go live (M-159)."""
		name = self.draft(["right", "right"])
		with _as(OWNER), self.assertRaisesRegex(frappe.ValidationError, "mark at least 3"):
			api_agents.take_live(name)
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "is_draft"), 1)

		wrong = self.draft(["right", "right", "right", "wrong"])
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			api_agents.take_live(wrong)

		ok = self.draft(["right", "right", "right"])
		with _as(OWNER):
			api_agents.take_live(ok)
		self.assertEqual(frappe.db.get_value(DOCTYPE, ok, "is_draft"), 0)


class TestStaleSetups(CreationCase):
	def test_abandon_stale_marks_only_old_open_setups(self):
		"""A setup untouched for 30 days closes; a fresh one stays open for its person."""
		old, _p1 = self.ready_setup()
		fresh = _make_setup(OTHER, [_make_part(OTHER)])
		frappe.db.set_value(
			SETUP, old.name, "modified", add_days(now_datetime(), -31), update_modified=False
		)
		jarvis_agent_setup.abandon_stale()
		self.assertEqual(frappe.db.get_value(SETUP, old.name, "status"), "abandoned")
		self.assertEqual(frappe.db.get_value(SETUP, fresh.name, "status"), "open")
