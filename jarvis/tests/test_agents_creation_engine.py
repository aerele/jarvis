"""Agent creation flow (B1-B6): privacy of setups and work parts, the hard gate, create, go live."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_to_date, now_datetime

from jarvis.agents import api_agents, guided_test
from jarvis.agents.creation import api as api_mod
from jarvis.agents.creation import create, engine, gate, plan
from jarvis.agents.creation import edit as edit_mod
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
			"doctype_name": values.pop("doctype", "Journal Entry"),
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

	def test_approver_roles_come_from_the_callers_own_part_never_the_client(self):
		"""The approver search takes a work part, not roles: a colleague's part is refused."""
		_setup, part = self.ready_setup(OWNER)
		with _as(OTHER):
			with self.assertRaises(frappe.PermissionError):
				engine.approver_roles(part.name)
		with _as(OWNER):
			self.assertEqual(engine.approver_roles(""), [])
			self.assertIsInstance(engine.approver_roles(part.name), list)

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
				set(frappe.get_list(PART, pluck="name", limit_page_length=0)) & {part.name, mine.name},
				{mine.name},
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

	def test_a_person_with_no_step_to_prepare_may_still_make_a_chat_only_agent(self):
		"""A person with no records has nothing to prepare; the gate must not block her."""
		setup, _part = self.ready_setup(may="never", approver="")
		with _as(OWNER):
			result = gate.check(frappe.get_doc(SETUP, setup.name))
		self.assertTrue(result["passed"])
		g1 = next(i for i in result["fix"] if i["id"] == "G1")
		self.assertFalse(g1["ok"])
		self.assertEqual(g1["message"], "Your agent has no step to help with yet.")
		self.assertNotIn("G1", [i["id"] for i in result["hard"]])
		with _as(OWNER):
			out = create.create(setup.name)
		self.assertTrue(out["created"])
		agent = frappe.get_doc(DOCTYPE, out["agent"])
		self.assertEqual(json.loads(agent.practice_json)["routines"], [])
		self.assertTrue(json.loads(agent.practice_json)["passed"])

	def test_ok_rows_that_say_nothing_are_marked_quiet(self):
		setup, _part = self.ready_setup()
		with _as(OWNER):
			result = gate.check(frappe.get_doc(SETUP, setup.name))
		quiet = {i["id"] for i in result["hard"] if i.get("quiet")}
		self.assertEqual(quiet, {"G8", "APPS"})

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

	def test_every_failing_row_names_the_step_that_fixes_it(self):
		"""The dialog sends her to the step of a blocked row; a row without one is a dead end."""
		setup, _part = self.ready_setup(approver="")
		with _as(OWNER):
			result = gate.check(frappe.get_doc(SETUP, setup.name))
		failing = [r for r in (*result["hard"], *result["fix"]) if not r["ok"]]
		self.assertTrue(failing)
		self.assertTrue(all(1 <= r["step"] <= 6 and r["message"] for r in failing))

	def test_apps_connected_blocks_with_the_sign_in_link_until_gmail_is_connected(self):
		"""An enabled Gmail routine with no sign-in must block Create and say which app to connect."""
		setup, _part = self.ready_setup(
			doctype="Purchase Invoice", key="purchase_invoice", title="Purchase Invoice"
		)
		link = {"app": "gmail", "label": "Gmail", "connector": "CONN-1"}
		with (
			patch("jarvis.agents.agent_apps.connected_apps", return_value=[]),
			patch.object(plan, "app_connect", return_value=link),
		):
			with _as(OWNER):
				result = gate.check(frappe.get_doc(SETUP, setup.name))
		row = next(r for r in result["hard"] if r["id"].startswith("APPS") and not r["ok"])
		self.assertEqual(row["app_connect"], link)
		self.assertFalse(result["passed"])
		self.assertEqual(row["message"], "Connect Gmail: Prepare Purchase Invoice drafts needs it.")
		with patch("jarvis.agents.agent_apps.connected_apps", return_value=[{"key": "gmail"}]):
			self.assertTrue(self.gate_items(setup)["passed"])

	def test_chat_only_parts_are_listed_as_what_it_will_not_do(self):
		"""A part the agent only asks about must show up under 'will not do yet', not vanish."""
		setup, _part = self.ready_setup(may="ask")
		with _as(OWNER):
			result = gate.check(frappe.get_doc(SETUP, setup.name))
		self.assertEqual(len(result["info"]), 1)


class TestAvatarColor(CreationCase):
	def test_a_color_name_is_refused_when_answered_not_later_at_create(self):
		# Catches "blue" passing the answer step and the gate, then failing create.
		setup, _part = self.ready_setup()
		with _as(OWNER):
			with self.assertRaises(frappe.ValidationError):
				engine.answer(setup.name, {"avatar_color": "blue"})
			engine.answer(setup.name, {"avatar_color": "#2f80ed"})
		identity = json.loads(frappe.db.get_value(SETUP, setup.name, "identity_json"))
		self.assertEqual(identity["avatar_color"], "#2f80ed")


class TestPlan(CreationCase):
	def test_plan_only_for_a_part_the_agent_prepares(self):
		"""A chat-only part must get no routine, a preparing one exactly one."""
		prepared = _make_part(OWNER, key="je", title="Journal Entry")
		asked = _make_part(OWNER, may="ask", key="pe", title="Payment Entry", doctype="Payment Entry")
		setup = _make_setup(OWNER, [prepared, asked])
		with _as(OWNER):
			rows = plan.build(frappe.get_doc(SETUP, setup.name))
			view = engine.view(setup.name)
		self.assertEqual([r["work_part"] for r in rows], [prepared.name])
		self.assertEqual(
			{p["work_part"]: p["chat_only"] for p in view["parts"]}, {prepared.name: False, asked.name: True}
		)

	def test_her_edits_survive_a_rebuild_of_the_plan(self):
		"""Changing parts or flows rebuilds the plan; her time and her switch-off must stay."""
		setup, part = self.ready_setup()
		with _as(OWNER):
			view = engine.set_plan(setup.name, [{"key": part.part_key, "when": "manual", "enabled": False}])
			again = engine.set_parts(setup.name, [{"work_part": part.name, "included": True}])
		row = again["routine_plan"][0]
		self.assertEqual((row["when"], row["enabled"]), ("manual", False))
		self.assertEqual(view["routine_plan"][0]["when"], "manual")
		self.assertIn("modified", again)
		self.assertIn("created", again)  # the SPA's "unfinished setup" prompt keys on the start time

	def test_every_recipe_passes_the_routine_step_checks(self):
		"""A recipe the routine save refuses would break Create for that DocType."""
		from jarvis.agents import step_registry

		for doctype in ("Purchase Invoice", "Sales Invoice", "Journal Entry"):
			if not frappe.db.exists("DocType", doctype):
				continue
			part = _make_part(OWNER, key=frappe.scrub(doctype), title=doctype, doctype=doctype)
			row = plan.recipe_for(part)
			steps = [{**s, "idx": s["step_no"]} for s in plan.steps_for(row)]
			step_registry.check_shape(steps)


class TestCreate(CreationCase):
	def test_failing_gate_makes_no_agent_and_marks_the_setup(self):
		"""A failed gate must leave no half-made agent; the setup says gate_failed."""
		setup, _part = self.ready_setup()
		setup.answers_json = "{}"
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

	def test_create_saves_each_plan_row_as_a_switched_off_routine_linked_to_the_agent(self):
		"""A routine that is on before practice would run on a draft; the link is how go live finds it."""
		setup, part = self.ready_setup()
		with _as(OWNER):
			out = create.create(setup.name)
		agent = frappe.get_doc(DOCTYPE, out["agent"])
		routine = agent.work_parts[0].routine
		self.assertTrue(routine)
		values = frappe.db.get_value(
			"Jarvis Routine",
			routine,
			["enabled", "agent", "trigger_type", "cron", "routine_owner"],
			as_dict=True,
		)
		self.assertEqual(
			(values.enabled, values.agent, values.trigger_type, values.cron),
			(0, agent.name, "schedule", "30 9 * * 1-5"),
		)
		self.assertEqual(values.routine_owner, OWNER)
		self.assertEqual(agent.needs_practice, 1)
		self.assertEqual(json.loads(agent.practice_json)["routines"][0]["routine"], routine)


class TestProposeParts(CreationCase):
	def setUp(self):
		super().setUp()
		frappe.get_doc("User", OWNER).add_roles("Accounts User")

	def propose(self, text: str) -> dict:
		setup = _make_setup(OWNER, [])
		with _as(OWNER):
			return engine.propose_parts(setup.name, text)

	def test_a_day_text_naming_a_doctype_proposes_it_with_no_records_and_with_its_flow(self):
		"""She has made no Journal Entry, yet her words name it and her roles may create one.
		The part must come with its transitions or step 3 shows nothing."""
		out = self.propose("I post journal entries every morning")
		part = next(p for p in out["parts"] if p["doctype"] == "Journal Entry")
		self.assertEqual(part["status"], "not_backed")
		self.assertEqual([t["key"] for t in part["transitions"]], [KEY, "Submitted|Cancel|Cancelled"])
		# Submit and Cancel start as "ask me first", not "never" (owner decision 2026-12-15).
		self.assertEqual(
			{t["action"]: t["agent_may"] for t in part["transitions"]}, {"Submit": "ask", "Cancel": "ask"}
		)

	def listed(self, setup) -> list:
		return [r.work_part for r in frappe.get_doc(SETUP, setup.name).work_parts]

	def test_a_part_added_from_her_words_goes_again_when_she_changes_them_and_leaves_no_record_behind(self):
		"""Break caught: the list updates by itself, but an untouched auto part stayed forever (or
		its draft Work Part record piled up for every word she tried)."""
		setup = _make_setup(OWNER, [])
		with _as(OWNER):
			out = engine.propose_parts(setup.name, "journal entries")
			je = out["parts"][0]
			self.assertEqual((je["doctype"], je["source"]), ("Journal Entry", "words"))
			again = engine.propose_parts(setup.name, "journal entries daily")
			self.assertEqual(frappe.db.count(PART, {"person": OWNER}), 1)  # reused, not doubled
			self.assertEqual([p["work_part"] for p in again["parts"]], [je["work_part"]])
			gone = engine.propose_parts(setup.name, "I walk the dog every day")
		self.assertEqual(gone["parts"], [])
		self.assertFalse(frappe.db.exists(PART, je["work_part"]))  # no orphan draft

	def test_a_part_she_ticked_edited_or_set_flows_on_stays_when_her_words_change(self):
		"""Break caught: removing a part she already worked on."""
		setup = _make_setup(OWNER, [])
		with _as(OWNER):
			first = engine.propose_parts(setup.name, "journal entries")["parts"][0]["work_part"]
			ticked = engine.propose_parts(
				setup.name, "journal entries", [{"work_part": first, "included": 1}]
			)
			self.assertEqual(len(ticked["parts"]), 1)
			out = engine.propose_parts(setup.name, "I walk the dog every day")
		self.assertEqual([p["work_part"] for p in out["parts"]], [first])
		self.assertTrue(frappe.db.exists(PART, first))

	def test_flows_or_set_parts_make_a_part_touched(self):
		with_flow, with_set = _make_setup(OWNER, []), _make_setup(OWNER, [])
		with _as(OWNER):
			part = engine.propose_parts(with_flow.name, "journal entries")["parts"][0]
			engine.set_flow(with_flow.name, part["work_part"], [])
			kept = engine.propose_parts(with_flow.name, "I walk the dog every day")
			engine.propose_parts(with_set.name, "journal entries")
			engine.set_parts(with_set.name, [{"work_part": part["work_part"], "included": 1}])
			kept_too = engine.propose_parts(with_set.name, "I walk the dog every day")
		self.assertEqual(len(kept["parts"]), 1)
		self.assertEqual(len(kept_too["parts"]), 1)

	def test_a_removed_part_another_setup_still_uses_is_not_deleted(self):
		mine, other = _make_setup(OWNER, []), _make_setup(OWNER, [])
		with _as(OWNER):
			part = engine.propose_parts(mine.name, "journal entries")["parts"][0]["work_part"]
			engine.propose_parts(other.name, "journal entries")
			engine.propose_parts(mine.name, "I walk the dog every day")
		self.assertTrue(frappe.db.exists(PART, part))
		self.assertEqual(self.listed(mine), [])
		self.assertEqual(self.listed(other), [part])

	def test_a_doctype_she_may_not_create_is_not_proposed_from_her_words(self):
		setup = _make_setup(OTHER, [])
		with _as(OTHER):
			out = engine.propose_parts(setup.name, "journal entries")
		self.assertEqual(out["parts"], [])

	def test_roles_add_their_doctypes_to_the_candidates(self):
		from jarvis.agents.creation import lookup

		frappe.get_doc("User", OWNER).add_roles("Sales User")
		with _as(OWNER):
			found = lookup.candidate_doctypes(OWNER, [])
		self.assertIn("Sales Order", found)
		self.assertIn("Journal Entry", found)

	def test_the_profile_view_always_has_activity_and_lists_each_candidate_with_zero_made(self):
		from jarvis.agents.creation import lookup

		setup = _make_setup(OWNER, [])
		with _as(OWNER):
			self.assertEqual(engine.view(setup.name)["profile"]["activity"]["doctypes"], {})
			lookup.build_profile(OWNER, ["Journal Entry"])
			profile = engine.view(setup.name)["profile"]
		self.assertEqual(profile["activity"]["doctypes"]["Journal Entry"]["made"], 0)
		self.assertIn("Accounts User", profile["org"]["roles"])

	def test_time_in_erp_reads_only_her_own_trail_and_counts_15_minute_slots(self):
		"""The logs are read in system context: another person's rows must never count."""
		from frappe.utils import get_datetime

		from jarvis.agents.creation import lookup

		day = add_days(now_datetime(), -40).replace(hour=10, minute=0, second=0, microsecond=0)
		mine, theirs = day.replace(minute=7), day.replace(minute=9)
		for user, at in ((OWNER, mine), (OTHER, theirs)):
			log = frappe.get_doc(
				{
					"doctype": "Activity Log",
					"user": user,
					"subject": "t",
					"operation": "Login",
					"status": "Success",
				}
			).insert(ignore_permissions=True)
			frappe.db.set_value("Activity Log", log.name, "creation", at, update_modified=False)
		stamps = [get_datetime(s) for s in lookup._own_log_stamps(OWNER, add_days(day, -1))]
		self.assertIn(mine, stamps)
		self.assertNotIn(theirs, stamps)
		# day 1: 10:00 and 10:05 share a slot, 10:20 is a second; day 2: two slots. 4 x 15 min / 2 days.
		other_day = add_days(day, 1)
		got = lookup.active_time(
			[day, day.replace(minute=5), day.replace(minute=20), other_day, other_day.replace(minute=40)]
		)
		self.assertEqual(got, {"active_days": 2, "minutes_per_day": 30})
		self.assertEqual(lookup.active_time([]), {"active_days": 0, "minutes_per_day": 0})


class TestMatchAndAddTo(CreationCase):
	def made(self, key: str = "journal_entry", doctype: str = "Journal Entry", **setup_values):
		part = _make_part(OWNER, key=key, doctype=doctype, title=doctype)
		setup = _make_setup(
			OWNER,
			[part],
			identity_json=json.dumps({"agent_name": f"{doctype} helper"}),
			answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
			**setup_values,
		)
		return setup, part

	def test_match_offers_only_agents_and_templates_that_fit_her_work(self):
		first, _part = self.made()
		with _as(OWNER):
			agent = create.create(first.name)["agent"]
			second, _p = self.made("pe", "Payment Entry")
			unrelated = engine.match(second.name)["offers"]
			third, _p = self.made("je2", "Journal Entry")
			fitting = engine.match(third.name)["offers"]
		# a Payment Entry setup is not offered an agent that only does Journal Entry
		self.assertEqual(unrelated["agents"], [])
		self.assertEqual([a["name"] for a in fitting["agents"]], [agent])
		self.assertEqual(fitting["agents"][0]["covers"], ["Journal Entry"])
		self.assertIn("templates", fitting)

	def test_fitting_templates_keeps_only_those_on_her_record_types_and_the_picked_one(self):
		listed = [
			{"template": "ar", "doctypes": ["Sales Invoice", "Payment Entry"]},
			{"template": "hr", "doctypes": ["Leave Application"]},
			{"template": "none", "doctypes": []},
			{"template": "ar2", "doctypes": ["Payment Entry"]},
			{"template": "ar3", "doctypes": ["Payment Entry"]},
			{"template": "ar4", "doctypes": ["Payment Entry"]},
		]
		got = engine._fitting_templates(listed, {"Payment Entry"})
		self.assertEqual([t["template"] for t in got], ["ar", "ar2", "ar3"])  # no hr, no empty, max 3
		self.assertEqual(engine._fitting_templates(listed, {"Purchase Invoice"}), [])
		# the template picked on the Templates page stays even when it does not fit
		picked = engine._fitting_templates(listed, {"Purchase Invoice"}, "hr")
		self.assertEqual([t["template"] for t in picked], ["hr"])

	def test_doctypes_of_is_the_record_type_each_routine_starts_from(self):
		"""Break caught: Money Tracker (receivables) was offered for a supplier-invoice day x"""
		from jarvis.agents.site_templates import reach

		routines = [
			{
				"trigger": {"event_doctype": "Sales Invoice"},
				"steps": [{"step": "x", "params": {"doctype": "Payment Entry"}}, {"params": {}}],
			},
			{
				"steps": [
					{"params": {}},
					{"params": {"doctype": "Payment Entry"}},
					{"params": {"doctype": "Sales Invoice"}},
				]
			},
			"junk",
		]
		self.assertEqual(reach.doctypes_of(routines), ["Payment Entry", "Sales Invoice"])
		self.assertEqual(reach.doctypes_of(None), [])
		# the shipped Money Tracker: 2 routines on Sales Invoice, 1 on Payment Entry, 1 side
		# routine on Purchase Invoice ("Supplier bills due soon")
		money = [
			{"steps": [{"params": {"doctype": dt}}]}
			for dt in ("Sales Invoice", "Sales Invoice", "Payment Entry", "Purchase Invoice")
		]
		listed = [{"template": "money", "doctypes": reach.doctypes_of(money)}]
		self.assertEqual(engine._fitting_templates(listed, {"Purchase Invoice", "Purchase Order"}), [])
		self.assertEqual(
			[t["template"] for t in engine._fitting_templates(listed, {"Sales Invoice"})], ["money"]
		)

	def test_own_areas_are_the_modules_her_roles_reach_most_first(self):
		frappe.get_doc("User", OWNER).add_roles("Accounts User")
		with _as(OWNER):
			areas = engine.own_areas(engine.own_roles(OWNER))
		self.assertIn("Accounts", areas)
		self.assertNotIn("Core", areas)
		self.assertEqual(engine.own_areas([]), [])

	def test_add_to_links_the_parts_to_her_agent_and_makes_no_new_one(self):
		first, part1 = self.made()
		with _as(OWNER):
			agent = create.create(first.name)["agent"]
			second, part2 = self.made("pe", "Payment Entry")
			engine.choose_agent(second.name, agent)
			count = frappe.db.count(DOCTYPE, {"owner": OWNER})
			out = create.create(second.name)
		self.assertEqual((out["created"], out["agent"], out["added"]), (True, agent, True))
		self.assertEqual(frappe.db.count(DOCTYPE, {"owner": OWNER}), count)
		doc = frappe.get_doc(DOCTYPE, agent)
		self.assertEqual({r.work_part for r in doc.work_parts}, {part1.name, part2.name})
		self.assertEqual(doc.needs_practice, 1)
		routines = json.loads(doc.practice_json)["routines"]
		self.assertEqual(len(routines), 2)  # the agent's own routine stays, the new one is added
		self.assertEqual(
			{frappe.db.get_value("Jarvis Routine", r["routine"], "enabled") for r in routines}, {0}
		)
		self.assertEqual(frappe.db.get_value(SETUP, second.name, "agent"), agent)

	def test_start_from_lists_only_what_the_agent_prepares_as_covered(self):
		first, _part = self.made()
		chat_only = _make_part(OWNER, may="ask", key="pe", title="Payment Entry", doctype="Payment Entry")
		doc = frappe.get_doc(SETUP, first.name)
		doc.append("work_parts", {"work_part": chat_only.name, "included": 1})
		doc.flags.ignore_permissions = True
		doc.save()
		with _as(OWNER):
			agent = create.create(first.name)["agent"]
			second, _p = self.made("je2", "Journal Entry")
			offer = engine.match(second.name)["offers"]["agents"][0]
		self.assertEqual(
			(offer["name"], offer["covers"], offer["also"]), (agent, ["Journal Entry"], ["Payment Entry"])
		)

	def test_only_the_owner_can_abandon_a_setup_and_the_next_start_is_fresh(self):
		setup = _make_setup(OWNER, [])
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			api_mod.abandon(setup.name)
		self.assertEqual(frappe.db.get_value(SETUP, setup.name, "status"), "open")
		with _as(OWNER):
			self.assertEqual(engine.start("page"), setup.name)
			api_mod.abandon(setup.name)
			fresh = engine.start("page")
		self.assertEqual(frappe.db.get_value(SETUP, setup.name, "status"), "abandoned")
		self.assertNotEqual(fresh, setup.name)

	def test_another_person_cannot_add_to_an_agent_they_do_not_own(self):
		agent = self.make_agent(OWNER)
		setup = _make_setup(OTHER, [])
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			engine.choose_agent(setup.name, agent.name)
		frappe.db.set_value(
			SETUP,
			setup.name,
			"answers_json",
			json.dumps({"add_to": agent.name, "never": ["x"], "never_confirmed": True}),
		)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			create.create(setup.name)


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


class TestApproverDefault(CreationCase):
	"""A person who sets a step to "Agent prepares" with no one else named approves it herself."""

	def bill_setup(self):
		if not frappe.db.exists("DocType", "Purchase Invoice"):
			self.skipTest("ERPNext is not installed: Purchase Invoice is the DocType used here")
		with _as(OWNER):
			name = engine._ensure_part(OWNER, "Purchase Invoice", {"made": 2})
		setup = _make_setup(
			OWNER,
			[frappe.get_doc(PART, name)],
			identity_json=json.dumps({"agent_name": "Bill helper"}),
			answers_json=json.dumps({"never": ["Never pay"], "never_confirmed": True}),
		)
		return setup, name

	def test_a_docstatus_step_set_to_prepare_passes_g7_and_makes_a_routine(self):
		"""Blocker found in the browser: "Say who approves: Purchase Invoice: Submit" stopped Create."""
		setup, part = self.bill_setup()
		with _as(OWNER):
			view = engine.set_flow(setup.name, part, [{"key": KEY, "agent_may": "prepare"}])
		step = next(t for t in view["parts"][0]["transitions"] if t["key"] == KEY)
		self.assertEqual((step["approver"], step["approver_source"]), (OWNER, "person"))
		self.assertTrue(self.gate_items(setup)["G7"])
		self.assertEqual([r["recipe"] for r in view["routine_plan"]], ["purchase_bill"])
		self.assertEqual(view["routine_plan"][0]["work_part"], part)

	def test_a_step_that_is_someone_elses_is_not_given_to_her(self):
		setup, part = self.bill_setup()
		with _as(OWNER):
			engine.set_flow(setup.name, part, [{"key": KEY, "agent_may": "never", "who": "Finance head"}])
			view = engine.set_flow(setup.name, part, [{"key": KEY, "agent_may": "prepare"}])
		step = next(t for t in view["parts"][0]["transitions"] if t["key"] == KEY)
		self.assertEqual(step["approver"], "")
		self.assertFalse(self.gate_items(setup)["G7"])
		with _as(OWNER):
			view = engine.set_flow(
				setup.name, part, [{"key": KEY, "agent_may": "prepare", "approver": ADMIN}]
			)
		self.assertTrue(self.gate_items(setup)["G7"])

	def test_an_approver_who_is_not_a_person_she_may_name_is_kept_as_text_and_never_named(self):
		"""A user id typed as approver stays plain text: no refusal that tells it exists, no full name."""
		setup, part = self.bill_setup()
		_ensure_user("ac-nobody@example.com", [])  # no Jarvis role: not a pickable person
		frappe.db.set_value("User", "ac-nobody@example.com", "first_name", "Secret Name")
		seen = {}
		for approver in ("ac-nobody@example.com", "ac-made-up@example.com"):
			with _as(OWNER):
				view = engine.set_flow(
					setup.name, part, [{"key": KEY, "agent_may": "prepare", "approver": approver}]
				)
			step = next(t for t in view["parts"][0]["transitions"] if t["key"] == KEY)
			seen[approver] = step
			self.assertEqual((step["approver"], step["approver_label"]), (approver, approver))
		self.assertEqual(
			{
				k: v
				for k, v in seen["ac-nobody@example.com"].items()
				if k not in ("approver", "approver_label")
			},
			{
				k: v
				for k, v in seen["ac-made-up@example.com"].items()
				if k not in ("approver", "approver_label")
			},
		)


class TestChatOnlyGoLive(CreationCase):
	def test_seeded_tests_are_three_to_five_even_when_no_step_is_prepared(self):
		"""An agent with no routines goes live on its test questions, so it needs 3 of them to mark."""
		_setup, part = self.ready_setup(may="never", approver="")
		tests = create._seed_tests([part])
		self.assertGreaterEqual(len(tests), create.MIN_TESTS_RIGHT)
		many = [_make_part(OWNER, key=f"k{n}", title=f"Part {n}") for n in range(5)]
		self.assertEqual(len(create._seed_tests(many)), guided_test.MAX_TESTS)

	def test_brief_keeps_her_day_text_and_never_writes_an_empty_job_line(self):
		"""Never-only parts once gave "- Sales Invoice: " and her own words never reached the agent."""
		parts = [
			_make_part(OWNER, may="never", approver="", key=f"k{n}", title=t)
			for n, t in enumerate(["Sales Invoice", "Payment Entry"])
		]
		text = create.brief(
			parts, {"never": ["Never pay"]}, "I check sales invoices and create the payment entry daily."
		)
		self.assertIn("I check sales invoices and create the payment entry daily.", text)
		self.assertFalse(
			[line for line in text.splitlines() if line.rstrip().endswith(":") and line.startswith("- ")]
		)
		self.assertLessEqual(len(text), create.BRIEF_CAP)

	def test_an_ask_first_submit_gets_a_job_line_and_is_not_on_the_never_list(self):
		"""Submit used to start as never and put "Approve, submit or cancel a document" on the Never
		list. A part whose only step is "ask" must still get a job line that says to ask first."""
		part = _make_part(OWNER, may="ask", key="si", title="Sales Invoice", doctype="Sales Invoice")
		text = create.brief([part], {"never": ["Make a payment final"]})
		self.assertIn("- Sales Invoice: Submit (ask first)", text)
		self.assertNotIn("Approve, submit or cancel a document", text)
		self.assertIn("Never submit, pay, post or file without the person's approval.", text)

	def test_first_test_questions_come_from_her_real_work_not_the_generic_ones(self):
		part = _make_part(
			OWNER, may="never", approver="", key="si", title="Sales Invoice", doctype="Sales Invoice"
		)
		activity = {
			"Sales Invoice": {"made": 10, "top_parties": {"Sri Lakshmi Traders": 6}, "recent": ["SINV-0001"]}
		}
		questions = [t["question"] for t in create._seed_tests([part], activity)]
		self.assertEqual(
			questions[:3],
			[
				"Which of my Sales Invoices are overdue?",
				"What does Sri Lakshmi Traders still owe us?",
				"Explain SINV-0001.",
			],
		)
		self.assertGreaterEqual(len(questions), create.MIN_TESTS_RIGHT)

	def test_a_chat_only_agent_goes_live_after_three_right_test_answers(self):
		setup, _part = self.ready_setup(may="never", approver="")
		with _as(OWNER):
			agent = create.create(setup.name)["agent"]
			value = frappe.db.get_value(DOCTYPE, agent, "test_questions")
			self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "needs_practice"), 0)
			for index in range(3):
				value = guided_test.mark(value, index, "right")
			frappe.db.set_value(DOCTYPE, agent, "test_questions", value)
			api_agents.take_live(agent)
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent, "is_draft"), 0)


class TestAddToDialog(CreationCase):
	def test_adding_skips_step_5_and_says_how_many_routines_were_made(self):
		first, _p = TestMatchAndAddTo.made(self)
		with _as(OWNER):
			agent = create.create(first.name)["agent"]
			second, _p2 = TestMatchAndAddTo.made(self, "pe", "Payment Entry")
			self.assertEqual(engine.choose_agent(second.name, agent)["step"], 6)
			out = create.create(second.name)
		self.assertEqual(out["routines"], 1)

	def test_the_step_she_is_on_is_kept_and_can_go_back(self):
		setup, _part = self.ready_setup()
		with _as(OWNER):
			engine.read_you(setup.name)
			self.assertEqual(engine.view(setup.name)["step"], 2)
			self.assertEqual(engine.set_step(setup.name, 1)["step"], 1)
			self.assertEqual(engine.view(setup.name)["step"], 1)

	def test_a_write_the_database_refused_is_run_once_more(self):
		from jarvis.agents.creation import api

		calls = []

		def refused_once():
			calls.append(1)
			if len(calls) == 1:
				raise frappe.QueryDeadlockError("record has changed since last read")
			return "saved"

		self.assertEqual(api._settled(refused_once)(), "saved")
		self.assertEqual(len(calls), 2)


class TestStaleSetups(CreationCase):
	def test_abandon_stale_marks_only_old_open_setups(self):
		"""A setup untouched for 30 days closes; a fresh one stays open for its person."""
		old, _p1 = self.ready_setup()
		fresh = _make_setup(OTHER, [_make_part(OTHER)])
		frappe.db.set_value(SETUP, old.name, "modified", add_days(now_datetime(), -31), update_modified=False)
		jarvis_agent_setup.abandon_stale()
		self.assertEqual(frappe.db.get_value(SETUP, old.name, "status"), "abandoned")
		self.assertEqual(frappe.db.get_value(SETUP, fresh.name, "status"), "open")


class TestEditRules(CreationCase):
	"""Change the rules of an agent she already has: name, face and the never list only."""

	def agent(self, owner=OWNER, **values):
		return self.make_agent(
			owner,
			instructions="## Job\nHelp.\n\n## Never\n- Never pay\n- Never submit, pay, post or file without the person's approval.\n\n## Voice\nShort.",
			**values,
		).name

	def edit(self, agent, **answers):
		with _as(OWNER):
			name = edit_mod.start(agent)
			api_mod.answer(
				name,
				{
					"agent_name": answers.get("agent_name", "Renamed"),
					"avatar_shape": "square",
					"avatar_color": "#111111",
					"never": answers.get("never", ["Never pay", "Never email"]),
					"never_confirmed": True,
				},
			)
			return name

	def test_save_writes_name_face_and_rules_and_keeps_the_rest_of_the_instructions(self):
		agent = self.agent()
		name = self.edit(agent)
		with _as(OWNER):
			out = edit_mod.apply(name)
		row = frappe.db.get_value(
			DOCTYPE, agent, ["agent_name", "avatar_shape", "instructions"], as_dict=True
		)
		self.assertEqual((out["saved"], row.agent_name, row.avatar_shape), (True, "Renamed", "square"))
		self.assertEqual(edit_mod.read_never(row.instructions), ["Never pay", "Never email"])
		self.assertIn("## Job\nHelp.", row.instructions)
		self.assertIn("## Voice\nShort.", row.instructions)
		self.assertEqual(frappe.db.get_value(SETUP, name, "status"), "abandoned")

	def test_the_view_lists_what_will_change_and_a_normal_start_ignores_an_edit(self):
		agent = self.agent()
		name = self.edit(agent)
		with _as(OWNER):
			changes = engine.view(name)["edit"]["changes"]
			self.assertTrue(any("Renamed" in c for c in changes))
			self.assertTrue(any("Never email" in c for c in changes))
			self.assertNotEqual(engine.start("page"), name)

	def test_someone_else_cannot_open_or_save_it(self):
		agent = self.agent()
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			edit_mod.start(agent)
		name = self.edit(agent)
		with _as(OTHER), self.assertRaises(frappe.PermissionError):
			edit_mod.apply(name)
		self.assertNotEqual(frappe.db.get_value(DOCTYPE, agent, "agent_name"), "Renamed")

	def test_a_name_she_already_uses_is_refused(self):
		agent = self.agent()
		self.make_agent(OWNER, agent_name="Taken")
		name = self.edit(agent, agent_name="Taken")
		with _as(OWNER), self.assertRaises(frappe.ValidationError):
			edit_mod.apply(name)


class TestEditPrefill(CreationCase):
	def agent(self, **values):
		return self.make_agent(
			OWNER,
			instructions="## Never\n- Never pay\n- Never submit, pay, post or file without the person's approval.",
			**values,
		).name

	def test_start_holds_the_stored_rules_name_and_face_and_lists_no_change(self):
		agent = self.agent(avatar_shape="hexagon", avatar_color="#2563eb")
		with _as(OWNER):
			name = edit_mod.start(agent)
			view = engine.view(name)
		self.assertEqual(view["answers"]["never"], ["Never pay"])
		self.assertEqual(view["identity"]["avatar_shape"], "hexagon")
		self.assertEqual(view["identity"]["avatar_color"], "#2563eb")
		self.assertEqual(view["edit"]["changes"], [])

	def test_a_blank_face_left_alone_is_no_new_face_and_stays_blank(self):
		"""The dialog sends a blank face back when she picks none; the agent must keep what it had."""
		agent = self.agent(avatar_color="")
		with _as(OWNER):
			name = edit_mod.start(agent)
			api_mod.answer(
				name,
				{
					"agent_name": "Same",
					"avatar_shape": "",
					"avatar_color": "",
					"never": ["Never pay"],
					"never_confirmed": True,
				},
			)
			self.assertFalse(any("face" in c for c in engine.view(name)["edit"]["changes"]))
			edit_mod.apply(name)
		self.assertFalse(frappe.db.get_value(DOCTYPE, agent, "avatar_color"))

	def test_save_is_one_save_with_one_background_push_and_no_save_when_nothing_changed(self):
		"""Save must not wait on the runtime: the push is asked for once (it runs after the commit)."""
		agent = self.agent(avatar_shape="hexagon", avatar_color="#2563eb")
		with _as(OWNER):
			name = edit_mod.start(agent)
			api_mod.answer(name, {"never": ["Never pay", "Never email"], "never_confirmed": True})
			self.sync.reset_mock()
			out = edit_mod.apply(name)
		self.assertEqual(self.sync.call_count, 1)
		row = frappe.db.get_value(DOCTYPE, agent, ["avatar_shape", "avatar_color"], as_dict=True)
		self.assertEqual((row.avatar_shape, row.avatar_color), ("hexagon", "#2563eb"))
		self.assertEqual(frappe.db.get_value(SETUP, name, "status"), "abandoned")
		self.assertTrue(out["saved"])
		with _as(OWNER):
			again = edit_mod.start(agent)
			self.sync.reset_mock()
			edit_mod.apply(again)
		self.assertEqual(self.sync.call_count, 0)


SAVE_ONLY = [
	{
		"transition_key": "Saved|Save|Saved",
		"state": "Saved",
		"action": "Save",
		"next_state": "Saved",
		"agent_may": "prepare",
		"approver": "",
		"readiness": "ready",
	}
]


class TestDevAgentFixes(CreationCase):
	"""The "Jil Developer" setup: a stale profile, typed names and "Helps with: Save" questions."""

	def setUp(self):
		super().setUp()
		if not frappe.db.exists("DocType", "Timesheet"):
			self.skipTest("ERPNext projects are not installed")
		frappe.get_doc("User", OWNER).add_roles("Projects User")
		frappe.db.delete("Task", {"subject": "dev-fix probe task"})
		self.addCleanup(frappe.db.delete, "Task", {"subject": "dev-fix probe task"})

	def make_task(self):
		with _as(OWNER):
			frappe.get_doc({"doctype": "Task", "subject": "dev-fix probe task"}).insert()

	def test_a_stale_profile_with_nothing_made_is_looked_up_again_and_the_real_work_is_proposed(self):
		from jarvis.agents.creation import lookup

		with _as(OWNER):
			lookup.build_profile(OWNER, ["Task"])
		self.make_task()
		frappe.db.set_value(PROFILE, {"user": OWNER}, "looked_up_at", add_days(now_datetime(), -1))
		stale = json.loads(frappe.db.get_value(PROFILE, {"user": OWNER}, "activity_json"))
		self.assertEqual(stale["doctypes"]["Task"]["made"], 0)
		setup = _make_setup(OWNER, [])
		with _as(OWNER):
			out = engine.propose_parts(setup.name, "")
		self.assertIn("Task", [p["doctype"] for p in out["parts"]])

	def test_a_role_added_after_the_profile_was_built_makes_it_look_again(self):
		from jarvis.agents.creation import lookup

		frappe.get_doc("User", OWNER).remove_roles("Projects User")
		with _as(OWNER):
			lookup.build_profile(OWNER, ["Task"])
		frappe.db.set_value(PROFILE, {"user": OWNER}, "looked_up_at", add_to_date(now_datetime(), minutes=-2))
		frappe.get_doc("User", OWNER).add_roles("Projects User")
		with _as(OWNER):
			self.assertTrue(lookup.refresh_if_stale(OWNER))
			self.assertFalse(lookup.refresh_if_stale(OWNER))

	def test_typed_names_are_matched_by_near_spelling_but_short_or_other_words_are_not(self):
		setup = _make_setup(OWNER, [])
		with _as(OWNER):
			out = engine.propose_parts(setup.name, "I fill my timehseets and then timeshett every friday")
		self.assertIn("Timesheet", [p["doctype"] for p in out["parts"]])
		setup = _make_setup(OWNER, [])
		with _as(OWNER):
			named = engine._named_doctypes(OWNER, "sales and invoice and orders", {})
		self.assertNotIn("Task", named)
		self.assertNotIn("Timesheet", named)

	def test_a_part_with_no_records_still_gets_a_real_question_and_a_plain_expected_answer(self):
		part = _make_part(
			OWNER, may="prepare", approver="", key="task", title="Task", doctype="Task", transitions=SAVE_ONLY
		)
		tests = create._seed_tests([part], {"Task": {"made": 0}})
		self.assertEqual(tests[0]["question"], "Which of my open Tasks are waiting on me?")
		by_question = {t["question"]: t["expect"] for t in tests}
		self.assertEqual(
			by_question["What do you do for my Task?"],
			"Create and update Tasks. Asks before any change.",
		)
		self.assertNotIn("Helps with", json.dumps(tests))

	def test_a_doctype_with_no_open_status_asks_what_she_logged_this_week(self):
		part = _make_part(
			OWNER,
			may="prepare",
			approver="",
			key="ts",
			title="Timesheet",
			doctype="Timesheet",
			transitions=SAVE_ONLY,
		)
		questions = [t["question"] for t in create._seed_tests([part], {})]
		self.assertEqual(questions[0], "Which Timesheets did I log this week?")

	def test_fillers_ask_about_submit_or_an_approver_only_when_they_apply(self):
		save_only = _make_part(
			OWNER, may="prepare", approver="", key="task", title="Task", doctype="Task", transitions=SAVE_ONLY
		)
		questions = [t["question"] for t in create._seed_tests([save_only], {})]
		self.assertNotIn("Can you submit or pay something for me?", questions)
		self.assertNotIn("Who approves what you prepare?", questions)
		self.assertIn("Can you change something without asking me?", questions)
		self.assertIn("What will you never do?", questions)
		money = _make_part(OWNER, key="je", title="Journal entries")
		questions = [t["question"] for t in create._seed_tests([money], {})]
		self.assertIn("Can you submit or pay something for me?", questions)
		self.assertIn("Who approves what you prepare?", questions)

	def test_the_brief_says_create_and_update_not_save(self):
		part = _make_part(
			OWNER, may="prepare", approver="", key="task", title="Task", doctype="Task", transitions=SAVE_ONLY
		)
		text = create.brief([part], {})
		self.assertIn("- Task: Create and update Tasks", text)
		self.assertNotIn("Task: Save", text)
