"""Agent settings (step library 1f and 2, template part 6): ``{{settings.x}}`` in a routine reads
the agent's setting at run time. Each test names the break it catches.

Nothing here commits (the job's commit and the enqueue are patched, as in the engine tests)."""

from __future__ import annotations

import json

import frappe

from jarvis.agents import agent_settings, api_settings, step_registry
from jarvis.agents.steps import placeholders
from jarvis.tests._user_agent_helpers import OTHER, OWNER, _as
from jarvis.tests.test_agents_builder_templates_use import TemplateUseCase
from jarvis.tests.test_agents_routine_engine import EngineCase

SETTING = "Jarvis Agent Setting"
THRESHOLD = {"key": "word", "type": "text", "label": "Find notes with", "default": "alpha"}
TONE = {
	"key": "tone",
	"type": "choice",
	"label": "Tone",
	"choices": ["Friendly", "Firm"],
	"default": "Friendly",
}
LIMIT = {"key": "limit", "type": "number", "label": "At most", "default": 5, "min": 1, "max": 50}


class SettingsCase(EngineCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete(SETTING)

	def shape(self, *steps, settings=("word",)):
		rows = [
			{
				"step_no": i + 1,
				"step": s[0],
				"params_json": json.dumps(s[1]),
				"out": s[2] if len(s) > 2 else "",
			}
			for i, s in enumerate(steps)
		]
		step_registry.check_shape(rows, settings)

	def todo_list(self, **params):
		return ("erp.list", {"doctype": "ToDo", "fields": ["name", "description"], **params}, "todos")


class TestSettingsAtRun(SettingsCase):
	def test_an_edit_reaches_the_next_run_of_a_saved_routine(self):
		"""SQ9: the routine keeps the placeholder, the run reads today's value. A routine that took
		the value at save would still use the old word after the owner changed it."""
		with _as(OWNER):
			for word in ("alpha", "beta"):
				frappe.get_doc({"doctype": "ToDo", "description": f"{self.marker} {word}"}).insert()
		agent_settings.declare(self.agent.name, [{**THRESHOLD, "default": f"{self.marker} alpha"}])
		name = self.routine(self.todo_list(filters={"description": ["like", "{{settings.word}}%"]}))
		first = json.loads(self.run_row(self.run_now(name)).state_json)["todos"]
		self.assertEqual([r["description"] for r in first], [f"{self.marker} alpha"])
		agent_settings.set_values(self.agent.name, {"word": f"{self.marker} beta"}, OWNER)
		second = json.loads(self.run_row(self.run_now(name)).state_json)["todos"]
		self.assertEqual([r["description"] for r in second], [f"{self.marker} beta"])
		stored = frappe.db.get_value("Jarvis Routine Step", {"parent": name, "step_no": 1}, "params_json")
		self.assertIn("{{settings.word}}", stored)

	def test_a_whole_value_setting_keeps_its_number(self):
		"""A number setting alone as a value reaches a step as a number, not as text (a limit)."""
		agent_settings.declare(self.agent.name, [LIMIT])
		rows = [
			{"step_no": 1, "step": "erp.list", "params_json": json.dumps({"limit": "{{settings.limit}}"})}
		]
		out = placeholders.fill_run(rows, OWNER, self.agent.name)
		self.assertEqual(json.loads(out[0]["params_json"])["limit"], 5)

	def test_a_setting_with_no_value_stops_the_start(self):
		"""A record setting nobody answered has no default: the run must refuse to start, not
		send the words {{settings.x}} to a filter."""
		agent_settings.declare(
			self.agent.name, [{"key": "company", "type": "link", "label": "Company", "doctype": "Company"}]
		)
		name = self.routine(self.todo_list(filters={"description": "{{settings.company}}"}))
		with self.assertRaisesRegex(frappe.ValidationError, "no value"):
			self.run_now(name)

	def test_defaults_stand_until_the_owner_answers(self):
		"""A fresh agent answers with its defaults; an answer replaces one; empty puts it back."""
		agent_settings.declare(self.agent.name, [THRESHOLD, TONE])
		self.assertEqual(agent_settings.values_of(self.agent.name), {"word": "alpha", "tone": "Friendly"})
		agent_settings.set_values(self.agent.name, {"tone": "Firm"}, OWNER)
		self.assertEqual(agent_settings.values_of(self.agent.name)["tone"], "Firm")
		agent_settings.set_values(self.agent.name, {"tone": ""}, OWNER)
		self.assertEqual(agent_settings.values_of(self.agent.name)["tone"], "Friendly")


class TestSettingsAtSave(SettingsCase):
	def test_a_setting_never_picks_a_target(self):
		"""M-102: even a DECLARED setting is refused where a record type, name, address, field,
		app or action goes (the sentence is the value-position one, not 'no such setting')."""
		refused = [
			self.todo_list(doctype="{{settings.word}}"),
			("erp.list", {"doctype": "ToDo", "fields": ["{{settings.word}}"]}, "todos"),
			self.todo_list(filters={"{{settings.word}}": "x"}),
			self.todo_list(order_by="{{settings.word}}"),
			("app.read", {"app": "{{settings.word}}", "action": "get", "fields": ["id"]}, "mail"),
			("app.read", {"app": "gmail", "action": "{{settings.word}}", "fields": ["id"]}, "mail"),
		]
		for step in refused:
			with (
				self.subTest(step=step),
				self.assertRaisesRegex(frappe.ValidationError, "value filled at run time"),
			):
				self.shape(step)
		write = (
			"erp.update",
			{
				"doctype": "ToDo",
				"values_from": "todos",
				"name": "{{settings.word}}",
				"fields": ["description"],
			},
		)
		with self.assertRaisesRegex(frappe.ValidationError, "value filled at run time"):
			self.shape(self.todo_list(), write)

	def test_a_setting_is_allowed_in_a_value_and_only_when_declared(self):
		self.shape(self.todo_list(filters={"description": ["like", "{{settings.word}}%"]}))
		self.shape(
			self.todo_list(),
			("think.json", {"prompt": "Tone {{settings.word}}", "input_from": "todos", "output_schema": {}}),
		)
		with self.assertRaisesRegex(frappe.ValidationError, "no setting with that name"):
			self.shape(self.todo_list(filters={"description": "{{settings.other}}"}))
		with self.assertRaisesRegex(frappe.ValidationError, "no setting with that name"):
			self.shape(self.todo_list(filters={"description": "{{settings.word}}"}), settings=())

	def test_a_saved_routine_checks_against_the_agents_own_settings(self):
		"""``check_steps`` reads the declared keys of the agent: another agent's key does not count."""
		other = self.make_agent(agent_name="Second", tools_json=self.agent.tools_json)
		agent_settings.declare(other.name, [THRESHOLD])
		rows = [
			{
				"step_no": 1,
				"step": "erp.list",
				"params_json": json.dumps(
					{"doctype": "ToDo", "fields": ["name"], "filters": {"description": "{{settings.word}}"}}
				),
				"out": "todos",
			}
		]
		with self.assertRaisesRegex(frappe.ValidationError, "no setting with that name"):
			step_registry.check_steps(rows, agent=self.agent.name)
		step_registry.check_steps(rows, agent=other.name)


class TestSettingsStore(SettingsCase):
	def test_only_the_owner_reads_or_changes_them(self):
		"""A person the agent is shared with must not see or change the owner's settings."""
		agent_settings.declare(self.agent.name, [THRESHOLD])
		with _as(OWNER):
			self.assertEqual(api_settings.get_agent_settings(self.agent.name)["data"][0]["key"], "word")
			api_settings.set_agent_settings(self.agent.name, {"word": "beta"})
		with _as(OTHER):
			with self.assertRaises(frappe.PermissionError):
				api_settings.get_agent_settings(self.agent.name)
			with self.assertRaises(frappe.PermissionError):
				api_settings.set_agent_settings(self.agent.name, {"word": "gamma"})
		self.assertEqual(agent_settings.values_of(self.agent.name)["word"], "beta")

	def test_an_answer_is_checked_by_its_type(self):
		agent_settings.declare(self.agent.name, [TONE, LIMIT])
		for values in ({"tone": "Rude"}, {"limit": 99}, {"limit": "5"}, {"limit": True}, {"nope": 1}):
			with self.subTest(values=values), self.assertRaises(frappe.ValidationError):
				agent_settings.set_values(self.agent.name, values, OWNER)

	def test_declare_keeps_an_answer_of_a_key_that_stays_and_drops_the_rest(self):
		agent_settings.declare(self.agent.name, [THRESHOLD, TONE], {"tone": "Firm"})
		agent_settings.declare(self.agent.name, [TONE, LIMIT])
		self.assertEqual(agent_settings.values_of(self.agent.name), {"tone": "Firm", "limit": 5})
		self.assertEqual(agent_settings.keys_of(self.agent.name), {"tone", "limit"})

	def test_a_stack_setting_declares_as_it_is(self):
		"""A stack's install question (type boolean, label, default) is a setting as written."""
		[spec] = agent_settings.check_specs(
			[{"key": "cc", "type": "boolean", "label": "Copy me", "default": True}]
		)
		self.assertEqual((spec["type"], spec["default"]), ("yesno", True))

	def test_a_bad_declaration_is_refused(self):
		bad = [
			[{**THRESHOLD, "key": "Bad Key"}],
			[{**THRESHOLD, "default": 5}],
			[{**LIMIT, "default": 500}],
			[{**TONE, "default": "Rude"}],
			[{**THRESHOLD}, {**THRESHOLD}],
			[{**THRESHOLD, "key": f"k{n}"} for n in range(agent_settings.MAX_SETTINGS + 1)],
			[{"key": "x", "type": "text", "label": "No default"}],
		]
		for specs in bad:
			with self.subTest(specs=specs), self.assertRaises(frappe.ValidationError):
				agent_settings.check_specs(specs)

	def test_deleting_the_agent_deletes_its_settings(self):
		"""A Link row would block the delete of the agent."""
		agent_settings.declare(self.agent.name, [THRESHOLD])
		frappe.delete_doc("Jarvis User Agent", self.agent.name, force=True)
		self.assertFalse(frappe.db.exists(SETTING, {"agent": self.agent.name}))


class TestTemplateInstallFillsSettings(TemplateUseCase):
	"""A template question with ``setting: true`` is not baked into the routine: its answer becomes
	the new agent's setting, and the routine keeps ``{{settings.key}}``."""

	QUESTION = {"key": "warn", "text": "Warn when more than", "type": "number", "default": 5, "setting": True}

	def with_setting(self, text="More than {{settings.warn}} notes are open.", question=True):
		snapshot = self.snapshot()
		[routine] = snapshot["routines"]
		[notify] = [s for s in routine["steps"] if s["step"] == "notify.owner"]
		notify["params"]["template"] = text
		if question:
			snapshot["questions"].append(dict(self.QUESTION))
		self.store_snapshot(snapshot)

	def test_the_answer_becomes_a_setting_and_the_routine_keeps_the_placeholder(self):
		self.with_setting()
		answers = {"how_many": 15, "warn": 9}
		out = self.ask(**self.make_args(answers))
		self.assertTrue(out["valid"], out)
		_card, _sealed, token = self.parked("save_agent", self.make_args(answers))
		self.assertTrue(self.confirm(token)["ok"])
		agent = frappe.db.get_value("Jarvis User Agent", {"owner": OWNER, "agent_name": "My notes"}, "name")
		self.assertEqual(agent_settings.values_of(agent), {"warn": 9})
		[routine] = frappe.get_all("Jarvis Routine", filters={"agent": agent}, pluck="name")
		stored = frappe.db.get_value("Jarvis Routine Step", {"parent": routine, "step_no": 2}, "params_json")
		self.assertIn("{{settings.warn}}", stored)

	def test_a_setting_nobody_declared_is_refused(self):
		"""The template uses {{settings.warn}} but has no setting question for it: the store refuses
		it when it is read (a routine would stop at every start)."""
		self.with_setting(question=False)
		out = self.ask(**self.make_args())
		self.assertFalse(out["valid"])
		self.assertIn("no setting with that name", json.dumps(out))
