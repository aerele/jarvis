"""Template carry: a template carries what a use case needs (stack pins, teammate slots, the
settings its routines read, agent steps as slots) and a make puts each in place for the person who
uses it, never more than that person could set by hand.

Each test names the break it catches. Nothing is committed."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

import frappe

from jarvis.agents import agent_settings, routine_store, runner, step_registry
from jarvis.agents.site_templates import api, carry, sharing, shipped, store, strip
from jarvis.agents.stacks import aerele, pins
from jarvis.agents.stacks import store as stack_store
from jarvis.agents.steps import agent_task
from jarvis.chat.actions_api import confirm_tool
from jarvis.tests import test_agents_shipped_templates as shipped_base
from jarvis.tests import test_agents_templates_store as base
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_builder_templates import NOTIFY_STEP, TemplateSaveCase
from jarvis.tests.test_agents_stacks import VALUES as STACK_VALUES
from jarvis.tests.test_agents_stacks_aerele import write_stack

TEMPLATE = sharing.TEMPLATE
ROUTINE = "Jarvis Routine"
ASK_TEXT = "Which of these notes matter most?"
TASK_TEXT = "Write a short summary of the notes."


def _step(no: int, step: str, params: dict, out: str = "") -> dict:
	return {"step_no": no, "step": step, "out": out, "params_json": json.dumps(params)}


class CarryCase(TemplateSaveCase):
	"""OWNER's agent A has a teammate B, one pinned site stack, one setting ``word`` (answered secretword)
	and a routine: list notes (limit = the setting), ask B a question, task A itself, tell the owner."""

	def setUp(self):
		super().setUp()
		self.helper = self.make_agent(OWNER, agent_name="Notes helper", enabled=1)
		frappe.db.set_value(
			DOCTYPE,
			self.agent.name,
			{"teammates_json": json.dumps([self.helper.name]), "computer": 1, "computer_in_routines": 1},
		)
		frappe.clear_document_cache(DOCTYPE, self.agent.name)
		agent_settings.declare(
			self.agent.name,
			[{"key": "word", "label": "Word to look for", "type": "text", "default": "invoice"}],
		)
		agent_settings.set_values(self.agent.name, {"word": "secretword"}, OWNER)
		# The base case made one routine of its own; this case saves only its own.
		frappe.db.delete("Jarvis Routine Step", {"parent": self.routine_name})
		frappe.db.delete(ROUTINE, {"name": self.routine_name})
		self.routine_name = self.carry_routine()

	def carry_routine(self) -> str:
		rows = [
			_step(
				1,
				"erp.list",
				{"doctype": "Note", "fields": ["name"], "filters": {"title": ["like", "{{settings.word}}%"]}},
				"n",
			),
			_step(
				2, "agent.ask", {"agent": self.helper.name, "question": ASK_TEXT, "input_from": "n"}, "pick"
			),
			_step(
				3,
				"agent.task",
				{"agent": self.agent.name, "task": TASK_TEXT, "input_from": "n", "allow_computer": True},
				"summary",
			),
			dict(NOTIFY_STEP, step_no=4),
		]
		name = routine_store.save_routine(
			{"agent": self.agent.name, "title": "Notes review", "steps": rows}, owner=OWNER
		)
		self.finish_run(name)
		return name

	def stack(self, owner: str = OWNER, with_user: str | None = None, **values):
		"""A published site stack. By default shared with the site-wide role (``Jarvis User``), the
		only kind a template carries; ``with_user`` shares it with that one person instead."""
		with _as(owner):
			doc = stack_store.save(owner, {**STACK_VALUES, **values})
			stack_store.publish(owner, doc.name, "minor")
		row = (
			{"principal_type": "User", "principal": with_user}
			if with_user
			else {"principal_type": "Role", "principal": "Jarvis User"}
		)
		with _as(owner):
			stack_store.set_access(owner, doc.name, "Shared", [row])
		return doc

	def pin(self, stack) -> None:
		with _as(OWNER):
			pins.add(OWNER, self.agent.name, stack.name)

	def saved_template(self):
		row = self.save_now(questions=[])
		with _as(OWNER):
			store.set_access(
				OWNER, row.name, sharing.SHARED, [{"principal_type": "User", "principal": OTHER}]
			)
		return row

	def slot_key(self, row) -> str:
		[slot] = [s for s in json.loads(row.snapshot_json)["agent"]["teammates"]]
		return slot["slot"]

	def make_as_other(self, row, *, slot_answer=None, name: str = "Made notes") -> dict:
		answers = {"word": "alpha"}
		if slot_answer is not None:
			answers["slot_" + self.slot_key(row)] = slot_answer
		args = {"agent_name": name, "template": {"use": row.template_id, "answers": answers}}
		_card, _sealed, token = self.parked("save_agent", args, user=OTHER)
		with _as(OTHER):
			out = confirm_tool(token)
		self.assertTrue(out["ok"], out)
		return out

	def made(self, name: str = "Made notes"):
		agent = frappe.db.get_value(DOCTYPE, {"owner": OTHER, "agent_name": name}, "*", as_dict=True)
		routines = frappe.get_all(  # test read
			ROUTINE,
			filters={"agent": agent.name},
			fields=["name", "enabled", "needs_fix", "ask_first", "apps_by_itself"],
		)
		return agent, routines

	def step_params(self, routine: str, step_no: int) -> dict:
		raw = frappe.db.get_value(
			"Jarvis Routine Step", {"parent": routine, "step_no": step_no}, "params_json"
		)
		return json.loads(raw)


class TestSaveCarries(CarryCase):
	def test_the_snapshot_holds_slots_stacks_and_settings_and_no_row_name(self):
		# Catches: a template that still drops its stacks, teammates or settings, or leaks a row name.
		stack = self.stack()
		self.pin(stack)
		row = self.saved_template()
		snapshot = json.loads(row.snapshot_json)
		agent = snapshot["agent"]
		self.assertEqual(agent["stacks"], [{"id": stack.stack_id, "version": "1.0.0"}])
		self.assertEqual(agent["teammates"], [{"slot": "notes_helper", "role": "Notes helper", "team": True}])
		self.assertEqual(agent["can_be_asked"], 1)
		steps = {s["step"]: s["params"] for s in snapshot["routines"][0]["steps"]}
		self.assertEqual(steps["agent.ask"]["agent"], "slot:notes_helper")
		self.assertEqual(steps["agent.task"]["agent"], "slot:self")
		[setting] = [q for q in snapshot["questions"] if q["key"] == "word"]
		self.assertEqual((setting["setting"], setting["default"], setting["type"]), (True, "invoice", "text"))
		text = json.dumps(snapshot)
		self.assertNotIn("value", setting, "the owner's own answer never travels")
		self.assertNotIn("secretword", text)
		for private in (
			self.agent.name,
			self.helper.name,
			self.agent.agent_id,
			self.helper.agent_id,
			stack.name,
		):
			if private != stack.stack_id:
				self.assertNotIn(private, text)

	def test_a_step_that_names_an_agent_row_is_refused(self):
		# Catches: a hand-edited or old template that carries another person's agent row name.
		row = self.saved_template()
		snapshot = json.loads(row.snapshot_json)
		snapshot["routines"][0]["steps"][1]["params"]["agent"] = self.helper.name
		with self.assertRaises(frappe.ValidationError):
			store.check_snapshot(snapshot, "Notes watch", "x")

	def test_slots_count_toward_the_question_cap(self):
		# Catches: questions plus slots passing the cap of 5 install questions.
		row = self.saved_template()
		snapshot = json.loads(row.snapshot_json)
		snapshot["questions"] = [
			{"key": f"q{n}", "text": f"Question {n}?", "type": "text", "default": f"word{n}", "setting": True}
			for n in range(5)
		]
		with self.assertRaises(frappe.ValidationError):
			store.check_snapshot(snapshot, "Notes watch", "x")


class TestInstall(CarryCase):
	def test_round_trip_installs_a_working_agent_for_another_person(self):
		# Catches: any carried part (stack, teammate, setting, agent steps) missing after the make.
		stack = self.stack(settings=[{"key": "tone", "label": "Tone", "type": "text", "default": "polite"}])
		self.pin(stack)
		row = self.saved_template()
		mine = self.make_agent(OTHER, agent_name="Other reader", enabled=1)
		self.make_as_other(row, slot_answer="Other reader")
		agent, routines = self.made()
		self.assertEqual(json.loads(agent.teammates_json), [mine.name])
		self.assertEqual(
			[(p.stack_id, p.version) for p in pins.pins_by_agent([agent.name])[agent.name]],
			[(stack.stack_id, "1.0.0")],
		)
		declared = {s["key"]: s for s in agent_settings.declared(agent.name)}
		self.assertEqual(set(declared), {"word", "tone"})
		self.assertEqual(declared["word"]["value"], "alpha")
		[routine] = routines
		self.assertEqual(routine.enabled, 0)
		self.assertFalse(routine.needs_fix)
		self.assertEqual(self.step_params(routine.name, 2)["agent"], mine.name)
		self.assertEqual(self.step_params(routine.name, 3)["agent"], agent.name)
		self.assertNotIn(self.helper.name, json.dumps(self.step_params(routine.name, 2)))

	def test_an_unfilled_slot_leaves_the_routine_off_with_a_plain_note(self):
		# Catches: an unresolved slot failing the install, or a routine that could run with no agent.
		row = self.saved_template()
		self.make_agent(OTHER, agent_name="Other reader", enabled=1)
		out = self.make_as_other(row, slot_answer=carry.NO_ONE)
		agent, [routine] = self.made()
		self.assertEqual(routine.enabled, 0)
		self.assertIn("needs one of your agents", routine.needs_fix)
		self.assertEqual(self.step_params(routine.name, 2)["agent"], "")
		self.assertFalse(agent.teammates_json)
		self.assertTrue(any("Routine 1 is off" in n for n in out["data"]["notes"]))
		with self.assertRaises(frappe.ValidationError), _as(OTHER):
			routine_store.set_enabled(routine.name, True, owner=OTHER)

	def test_a_person_with_no_agent_to_offer_installs_with_the_slot_empty(self):
		# Catches: a slot question nobody can answer blocking the install.
		row = self.saved_template()
		out = self.make_as_other(row)
		agent, [routine] = self.made()
		self.assertTrue(routine.needs_fix)
		self.assertFalse(agent.teammates_json)
		self.assertTrue(out["data"]["notes"])

	def test_dangerous_switches_arrive_off(self):
		# Catches: the computer, a step's computer switch or apps-by-itself riding in on a template.
		row = self.saved_template()
		self.make_as_other(row)
		agent, [routine] = self.made()
		self.assertEqual((agent.computer, agent.computer_in_routines, agent.allow_shell), (0, 0, 0))
		self.assertEqual(routine.apps_by_itself, 0)
		self.assertEqual(routine.ask_first, 1)
		self.assertFalse(self.step_params(routine.name, 3).get("allow_computer"))

	def test_a_slot_offers_only_the_persons_own_agents_that_may_be_asked(self):
		# Catches: a slot filled with an agent that may not be asked, or that is not the person's.
		blocked = self.make_agent(OTHER, agent_name="Closed one", enabled=1, can_be_asked=0)
		open_one = self.make_agent(OWNER, agent_name="Owner only", enabled=1)
		slots = [{"slot": "notes_helper", "role": "Notes helper", "team": True}]
		found = carry.slot_agents(OTHER, slots)
		self.assertEqual(found, {"notes_helper": {}})
		self.make_agent(OTHER, agent_name="Open one", enabled=1)
		self.assertEqual(set(carry.slot_agents(OTHER, slots)["notes_helper"]), {"Open one"})
		self.assertNotIn(open_one.name, json.dumps(carry.slot_agents(OTHER, slots)))
		self.assertNotIn(blocked.name, json.dumps(carry.slot_agents(OTHER, slots)))
		# An answer that is not on the offered list fills nothing.
		self.assertEqual(
			carry.slot_rows(slots, {"notes_helper": {"Open one": "x"}}, {"slot_notes_helper": "Owner only"}),
			{"notes_helper": None},
		)


class TestStacks(CarryCase):
	def test_a_stack_the_installer_cannot_use_is_left_out_and_the_install_goes_on(self):
		# Catches: a stack that is gone by install time reaching the new agent, or failing the install.
		stack = self.stack()
		self.pin(stack)
		row = self.saved_template()
		frappe.db.set_value("Jarvis Agent Stack", stack.name, "status", "Draft")
		out = self.make_as_other(row)
		agent, _routines = self.made()
		self.assertEqual(pins.pins_by_agent([agent.name]), {})
		self.assertTrue(any("stack(s) of the template were left out" in n for n in out["data"]["notes"]))

	def test_a_private_stack_pin_never_enters_the_template(self):
		# Catches: a private site stack's id or name showing to everyone the template is shared with.
		stack = self.stack(with_user=OTHER)
		self.pin(stack)
		row = self.saved_template()
		snapshot = json.loads(row.snapshot_json)
		self.assertNotIn("stacks", snapshot["agent"])
		self.assertIn("1 private stack(s) left out", row.stripped_json)
		with _as(OTHER):
			shown = json.dumps(api.get_template(row.name))
		for private in (stack.stack_id, stack.name, "Collections tone"):
			self.assertNotIn(private, row.snapshot_json + shown)

	def test_a_site_wide_stack_pin_travels(self):
		# Catches: the site-wide rule dropping every site stack.
		stack = self.stack()
		self.pin(stack)
		row = self.saved_template()
		self.assertEqual(
			json.loads(row.snapshot_json)["agent"]["stacks"], [{"id": stack.stack_id, "version": "1.0.0"}]
		)

	def test_a_version_that_is_gone_takes_the_newest_compatible_one(self):
		# Catches: a carried version that no longer exists failing, or an incompatible one being pinned.
		stack = self.stack()
		with _as(OWNER):
			stack_store.save(
				OWNER, {"description": "Polite wording for reminders. Use when one is drafted."}, stack.name
			)
			stack_store.publish(OWNER, stack.name, "minor")  # 1.1.0
		for carried, expected in (("1.0.5", "1.1.0"), ("0.9.0", None), ("1.0.0", "1.0.0")):
			plan, left = carry.stack_plan(OTHER, [{"id": stack.stack_id, "version": carried}], False)
			self.assertEqual([p["version"] for p in plan], [expected] if expected else [], carried)
			self.assertEqual(left, 0 if expected else 1)

	def test_a_shipped_template_carries_aerele_stacks_only(self):
		# Catches: a site stack of one person riding in a template every site imports.
		plan, left = carry.stack_plan(OTHER, [{"id": "site.collections-tone", "version": "1.0.0"}], True)
		self.assertEqual((plan, left), ([], 1))


class TestShippedFolders(shipped_base.ShippedCase):
	def setUp(self):
		super().setUp()
		self.content = Path(tempfile.mkdtemp(prefix="content-templates-"))
		self._start(patch("jarvis.agents.content_bundle.templates_dir", return_value=self.content))

	def put(self, data: dict, **change) -> Path:
		data = {**data, **change}
		path = self.content / f"{data['template_id'].split('.', 1)[1]}.json"
		path.write_text(shipped.file_text(data), encoding="utf-8")
		return path

	def test_files_come_from_the_app_folder_and_the_content_folder(self):
		# Catches: the content repo folder ignored, or the app folder dropped once it is set.
		_doc, data = self.exported()
		self.write(data)
		other = {**data, "template_id": "aerele.second"}
		self.put(other)
		counts = shipped.sync_shipped()
		self.assertEqual((counts["imported"], counts["skipped"]), (2, 0))
		self.assertTrue(self.row("aerele.collections-watch"))
		self.assertTrue(self.row("aerele.second"))

	def test_the_content_copy_wins_for_the_same_id(self):
		# Catches: the older app copy shadowing the content repo's newer one.
		_doc, data = self.exported()
		self.write(data, None)
		self.put(data, summary="From the content repo.")
		shipped.sync_shipped()
		self.assertEqual(self.row("aerele.collections-watch").summary, "From the content repo.")

	def test_a_bad_content_file_is_skipped_and_logged(self):
		# Catches: an edited content file importing, or one bad file stopping the others.
		_doc, data = self.exported()
		self.put(data, checksum="0" * 64)
		good = {**data, "template_id": "aerele.good-one"}
		self.put(good)
		with patch("frappe.log_error") as log:
			counts = shipped.sync_shipped()
		self.assertEqual((counts["imported"], counts["skipped"]), (1, 1))
		self.assertIsNone(self.row("aerele.collections-watch"))
		self.assertEqual(self.skipped_titles(log), [shipped.SKIPPED])

	def test_a_shipped_file_with_a_site_stack_is_skipped(self):
		# Catches: a site stack inside a shipped file passing the import.
		_doc, data = self.exported()
		snapshot = json.loads(json.dumps(data["snapshot"]))
		snapshot["agent"]["stacks"] = [{"id": "site.collections-tone", "version": "1.0.0"}]
		data = {**data, "snapshot": snapshot, "checksum": store.checksum(snapshot)}
		self.put(data)
		with patch("frappe.log_error"):
			counts = shipped.sync_shipped()
		self.assertEqual((counts["imported"], counts["skipped"]), (0, 1))

	def test_restore_finds_a_content_file(self):
		# Catches: restore reading only the app folder, so a taken-down content template never returns.
		_doc, data = self.exported()
		self.put(data)
		shipped.sync_shipped()
		row = self.row("aerele.collections-watch")
		with _as(base.SM_USER):
			api.remove_template(row.name)
		self.assertIn("aerele.collections-watch", shipped.removed_ids())
		with _as(base.SM_USER):
			out = api.restore_shipped_template("aerele.collections-watch")
		self.assertEqual(out["data"]["result"], "imported")


class TestStripSlots(CarryCase):
	def test_slot_keys_are_their_own_and_never_the_row(self):
		# Catches: two agents with the same name getting one slot, or a slot named by the row.
		used = set()
		keys = []
		for text in ("Notes helper", "Notes helper", "123", "Ünïcode agent", ""):
			key = strip.slot_key(text, used)
			used.add(key)
			keys.append(key)
		self.assertEqual(len(set(keys)), len(keys))
		for key in keys:
			self.assertRegex(key, strip.SLOT_KEY_RE.pattern)
			self.assertNotEqual(key, strip.SLOT_SELF)


def aerele_folder(case) -> None:
	"""Offer one Aerele stack, ``aerele.receivables`` with a ``remind_above`` setting, from a
	folder made for the test (CI has no checkout of the stacks repo)."""
	root = Path(tempfile.mkdtemp())
	case.addCleanup(shutil.rmtree, root, ignore_errors=True)
	write_stack(
		root,
		name="receivables",
		settings=[
			{
				"key": "remind_above",
				"type": "number",
				"label": "Send reminders only for invoices above",
				"default": 1000,
			}
		],
	)
	aerele._scan.cache_clear()
	case.addCleanup(aerele._scan.cache_clear)
	case._start(patch("jarvis.agents.content_bundle.stacks_dir", return_value=root / "stacks"))


class TestAereleStackCarry(CarryCase):
	def test_an_aerele_pin_travels_and_is_pinned_again_for_another_person(self):
		# Catches: the main path (Aerele folder stack -> template -> installer) losing the pin, its
		# skills or its settings.
		aerele_folder(self)
		self.assertIn("aerele.receivables", aerele.available())
		self.pin(frappe._dict(name="aerele.receivables"))
		row = self.saved_template()
		self.assertEqual(
			json.loads(row.snapshot_json)["agent"]["stacks"],
			[{"id": "aerele.receivables", "version": "1.0.0"}],
		)
		self.make_as_other(row)
		agent, _routines = self.made()
		[pin] = pins.pins_by_agent([agent.name])[agent.name]
		self.assertEqual((pin.stack_id, pin.version), ("aerele.receivables", "1.0.0"))
		with _as(OTHER):
			[view] = pins.view(agent.name, OTHER)
		slugs = [x["slug"] for x in view["skills"]]
		self.assertTrue(slugs)
		self.assertTrue(all(x.startswith("stk-aerelereceivables-") for x in slugs), slugs)
		self.assertIn("remind_above", {x["key"] for x in agent_settings.declared(agent.name)})

	def test_an_aerele_pin_installs_at_the_newest_version_whatever_the_template_carries(self):
		# Catches: a template saved at an old Aerele version pinning that old version (a major
		# behind) and waiting for an Accept that Aerele stacks no longer have.
		aerele_folder(self)
		self.pin(frappe._dict(name="aerele.receivables"))
		row = self.saved_template()
		snapshot = json.loads(row.snapshot_json)
		snapshot["agent"]["stacks"] = [{"id": "aerele.receivables", "version": "0.1.0"}]
		row.snapshot_json = json.dumps(snapshot)
		newest = aerele.available()["aerele.receivables"]["card"]["version"]
		self.make_as_other(row)
		agent, _routines = self.made()
		[pin] = pins.pins_by_agent([agent.name])[agent.name]
		self.assertEqual(pin.version, newest)


class TestOpenAgentChecks(CarryCase):
	def open_routine(self) -> str:
		row = self.saved_template()
		self.make_agent(OTHER, agent_name="Other reader", enabled=1)
		self.make_as_other(row, slot_answer=carry.NO_ONE)
		_agent, [routine] = self.made()
		return routine.name

	def test_an_empty_agent_stays_refused_everywhere_but_the_first_save_off(self):
		# Catches: the template's open agent leaking into a normal save, a run, Try it, a retry or any start.
		name = self.open_routine()
		agent = frappe.db.get_value(ROUTINE, name, "agent")
		rows = [
			_step(1, "agent.task", {"agent": "", "task": TASK_TEXT}, "t"),
			dict(NOTIFY_STEP, step_no=2),
		]
		with self.assertRaises(frappe.ValidationError), _as(OTHER):
			routine_store.save_routine({"agent": agent, "title": "Plain", "steps": rows}, owner=OTHER)
		for trigger in ("manual", "schedule", "document_event", "dry_run"):
			with self.subTest(trigger=trigger):
				try:
					run = runner.start(name, trigger=trigger, run_user=OTHER)
					runner.execute(run)
				except (frappe.ValidationError, frappe.PermissionError, step_registry.VagueSteps):
					continue
				status = frappe.db.get_value("Jarvis Routine Run", run, "status")
				self.assertNotEqual(status, "completed")
				try:
					again = runner.retry(run, OTHER)
					runner.execute(again)
				except (frappe.ValidationError, frappe.PermissionError, step_registry.VagueSteps):
					continue
				self.assertNotEqual(frappe.db.get_value("Jarvis Routine Run", again, "status"), "completed")
		with self.assertRaises(frappe.ValidationError), _as(OTHER):
			routine_store.set_enabled(name, True, owner=OTHER)

	def test_only_the_missing_agent_is_let_through(self):
		# Catches: the open-agent flag skipping any other check (the question, or whose agent it is).
		stranger = self.make_agent(OWNER, agent_name="Someone else's", enabled=1)
		no_question = [
			_step(1, "agent.ask", {"agent": "", "question": ""}, "q"),
			dict(NOTIFY_STEP, step_no=2),
		]
		with self.assertRaises(step_registry.VagueSteps):
			step_registry.check_steps(no_question, agent=self.agent.name, owner=OTHER, open_agents=True)
		foreign = [
			_step(1, "agent.task", {"agent": stranger.name, "task": TASK_TEXT}, "t"),
			dict(NOTIFY_STEP, step_no=2),
		]
		with self.assertRaises(frappe.ValidationError):
			step_registry.check_steps(foreign, agent=self.agent.name, owner=OTHER, open_agents=True)

	def test_a_draft_agent_is_named_only_by_its_own_routine(self):
		# Catches: the draft allowance letting a routine hand a task to any other draft, or a run on one.
		draft = self.make_agent(OWNER, agent_name="Draft one", enabled=1, is_draft=1)
		params = {"agent": draft.name, "task": TASK_TEXT}
		self.assertIsNone(agent_task.refusal(params, OWNER, "", draft.name))
		self.assertIn("still a draft", agent_task.refusal(params, OWNER, "", self.agent.name))
		self.assertIn("still a draft", agent_task.refusal(params, OWNER))  # a run names no asker


class TestForgedSlotAnswer(CarryCase):
	def test_an_answer_naming_another_persons_agent_leaves_the_slot_empty(self):
		# Catches: a forged slot answer putting someone else's agent on the new agent's team.
		row = self.saved_template()
		self.make_agent(OTHER, agent_name="Other reader", enabled=1)
		slots = json.loads(row.snapshot_json)["agent"]["teammates"]
		victim = self.helper.name  # OWNER's, enabled, may be asked
		forged = {slots[0]["slot"]: {"Forged": victim}}
		with patch.object(carry, "slot_agents", return_value=forged):
			self.make_as_other(row, slot_answer="Forged")
		agent, [routine] = self.made()
		self.assertFalse(agent.teammates_json)
		self.assertNotIn(victim, json.dumps(self.step_params(routine.name, 2)))
		self.assertEqual(routine.enabled, 0)
		self.assertIn("needs one of your agents", routine.needs_fix)


class TestPagePathInstall(CarryCase):
	def test_the_creation_page_make_gives_the_same_rows_as_the_builder_make(self):
		# Catches: the page's "Start from" make skipping routines, stack pins, settings or teammates
		# (it once called only create_card), or leaking the owner's row names.
		from jarvis.agents.creation import create

		aerele_folder(self)
		self.pin(frappe._dict(name="aerele.receivables"))
		row = self.saved_template()
		mine = self.make_agent(OTHER, agent_name="Other reader", enabled=1)
		self.make_as_other(row, slot_answer="Other reader")
		built, built_routines = self.made()

		doc = frappe._dict(template=row.template_id, owner_user=OTHER)
		answers = {"template": {"word": "alpha", "slot_" + self.slot_key(row): "Other reader"}}
		with _as(OTHER):
			page, notes = create._make_from_template(doc, {"agent_name": "Page notes"}, answers, [])
		page_row, page_routines = self.made("Page notes")

		def shape(agent, routines):
			[routine] = routines
			return {
				"teammates": json.loads(agent.teammates_json),
				"pins": [(p.stack_id, p.version) for p in pins.pins_by_agent([agent.name])[agent.name]],
				"settings": {s["key"]: s["value"] for s in agent_settings.declared(agent.name)},
				"routine": (routine.enabled, routine.ask_first, routine.needs_fix),
				"ask_agent": self.step_params(routine.name, 2)["agent"],
				"task_agent": self.step_params(routine.name, 3)["agent"] == agent.name,
			}

		self.assertEqual(shape(page_row, page_routines), shape(built, built_routines))
		self.assertEqual(shape(page_row, page_routines)["pins"], [("aerele.receivables", "1.0.0")])
		self.assertEqual(shape(page_row, page_routines)["ask_agent"], mine.name)
		self.assertEqual((page_routines[0].enabled, page_routines[0].ask_first), (0, 1))
		self.assertNotIn(
			self.helper.name, json.dumps([self.step_params(page_routines[0].name, 2), page.teammates_json])
		)
		self.assertIsInstance(notes, list)
