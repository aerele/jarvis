"""Site templates, slice S1: storage (``jarvis.agents.site_templates``; design
plans/2026-12-07-templates-via-builder-design.md sections 2, 3c and 7).

- The strip table: one case per row, for the agent, the routine and the step settings, and a
  check that every field of ``Jarvis User Agent`` and ``Jarvis Routine`` has a row.
- The allow-list drops unknown keys at every level of a snapshot.
- The save checks: a live agent of the owner, tried routines, the caps, the questions, the
  snapshot size, and the strict portable check on every kind of text.
- Owner-only writes; anyone else gets the same words as for a missing template; sharing with a
  person or a role lets them read it, never change it; site-wide sharing needs a Jarvis admin.
- The permission query conditions select exactly what ``has_permission`` allows.
- Copy only: a made agent keeps its stamp and is never touched by a change or a delete.
- The endpoint shapes.

Nothing is committed."""

from __future__ import annotations

import hashlib
import json
from unittest.mock import patch

import frappe
from frappe.utils import cint

from jarvis.agents import contract, routine_store
from jarvis.agents.site_templates import api, sharing, store, strip
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, UserAgentCase, _as
from jarvis.tests.test_part3_security import _ensure_user

TEMPLATE = sharing.TEMPLATE
ACCESS = sharing.ACCESS
ROUTINE = "Jarvis Routine"
RUN = "Jarvis Routine Run"
STRANGER = "tpl-stranger@example.com"
ROLE_READER = "tpl-role-reader@example.com"
SM_USER = "tpl-sysman@example.com"
ADMIN_OWNER = "tpl-admin@example.com"
READER_ROLE = "Tpl Test Readers"
NOTIFY = {"step_no": 1, "step": "notify.owner", "params_json": '{"template": "Your digest is ready."}'}
_LAYOUT = ("Section Break", "Column Break", "Tab Break")


def _row(**values) -> frappe._dict:
	"""A ``Jarvis User Agent`` as ``strip_agent`` reads it, every field at its plain default."""
	row = frappe._dict(
		agent_name="Collections",
		description="Chases invoices",
		instructions="Find overdue invoices.",
		company_notes="",
		ability_level="Can make changes",
		tools_json="[]",
		avatar_shape="circle",
		avatar_color="",
		model_ref="",
		visibility="Private",
		access=[],
		connector_actions=[],
		skills_json="",
		own_skills=[],
		stack_pins=[],
		test_questions="",
		memory_enabled=1,
		routines_enabled=1,
		apps_enabled=0,
		apps=[],
		files_enabled=1,
		web_enabled=1,
		money_cap=0,
		enabled=1,
		is_draft=0,
		agent_id="agent-u-0123456789",
		allow_shell=0,
		telegram_enabled=0,
		telegram_bot_token="",
		telegram_bot_username="",
		telegram_bot_name="",
		telegram_changes=0,
		telegram_groups=0,
		allow_browser=0,
		browser_mode="Listed sites only",
		browser_sites="",
		computer=0,
		computer_ask_first=0,
		computer_sites_mode="list",
		computer_sites="",
	)
	row.update(values)
	return row


def _routine_row(**values) -> frappe._dict:
	row = frappe._dict(
		name="zz-routine",
		title="Weekly digest",
		agent="zz-agent",
		routine_owner=OWNER,
		enabled=1,
		ask_first=0,
		trigger_type="manual",
		max_items=0,
		max_model_calls=0,
		steps=[frappe._dict(NOTIFY)],
	)
	row.update(values)
	return row


def _keys(node) -> set:
	"""Every key at every level of ``node``."""
	if isinstance(node, dict):
		return set(node) | {k for v in node.values() for k in _keys(v)}
	if isinstance(node, list):
		return {k for v in node for k in _keys(v)}
	return set()


# --------------------------------------------------------------------------- #
# the strip table, as data: (fields of the row, values set on the row, what the snapshot holds)
# ``None`` = left out: no value set here, and no key of that name, is anywhere in the snapshot.
# --------------------------------------------------------------------------- #
AGENT_CASES = (
	(
		("agent_name", "description"),
		{"agent_name": "Mark name", "description": "Mark description"},
		{"agent_name": "Mark name", "description": "Mark description"},
	),
	(("instructions",), {"instructions": "Mark brief."}, {"instructions": "Mark brief."}),
	(("company_notes",), {"company_notes": "zz-company-notes"}, None),
	(("ability_level",), {"ability_level": "Read only"}, None),
	(
		("tools_json",),
		{"ability_level": "Custom", "tools_json": '["get_list", "get_doc"]'},
		{"tools": ["get_doc", "get_list"]},
	),
	(
		("avatar_shape", "avatar_color"),
		{"avatar_shape": "square", "avatar_color": "teal"},
		{"avatar_shape": "square", "avatar_color": "teal"},
	),
	(("model_ref",), {"model_ref": "zz-provider/zz-model"}, None),
	(
		("memory_enabled", "web_enabled", "files_enabled", "routines_enabled"),
		{"memory_enabled": 0, "web_enabled": 1, "files_enabled": 0, "routines_enabled": 1},
		{"memory_enabled": 0, "web_enabled": 1, "files_enabled": 0, "routines_enabled": 1},
	),
	(("apps",), {"apps": [frappe._dict(app_key="gmail", added_by="zz-added-by")]}, {"apps": ["gmail"]}),
	(("apps_enabled",), {"apps_enabled": 1}, None),
	(("connector_actions",), "connector", None),  # its own test: needs a connector row
	(("money_cap",), {"money_cap": 50000}, {"money_cap": 50000.0}),
	(("own_skills",), "skills", None),  # its own test: skills go to the top level
	(("skills_json",), {"skills_json": '["zz-old-skill"]'}, None),
	(("stack_pins",), {"stack_pins": [frappe._dict(stack="zz-stack-row", stack_id="site.zz-stack")]}, None),
	(("test_questions",), {"test_questions": '[{"q": "zz-test-question"}]'}, None),
	(
		("visibility", "access"),
		{"visibility": "Shared", "access": [frappe._dict(principal_type="User", principal="zz-sharee")]},
		None,
	),
	(("enabled", "is_draft"), {"enabled": 1, "is_draft": 0}, None),
	(
		("agent_id", "template_id", "template_version"),
		{"agent_id": "agent-u-zzzzzzzzzz", "template_id": "site.zz-other", "template_version": 4},
		None,
	),
	(("allow_shell",), {"allow_shell": 1}, None),
	(
		(
			"telegram_enabled",
			"telegram_bot_token",
			"telegram_bot_username",
			"telegram_bot_name",
			"telegram_changes",
			"telegram_groups",
		),
		{
			"telegram_enabled": 1,
			"telegram_bot_token": "zz-bot-token",
			"telegram_bot_username": "zz_bot_user",
			"telegram_bot_name": "zz-bot-name",
			"telegram_changes": 1,
			"telegram_groups": 1,
		},
		None,
	),
	(
		("allow_browser", "browser_mode", "browser_sites"),
		{"allow_browser": 1, "browser_mode": "zz-mode", "browser_sites": "zz-site.example"},
		None,
	),
	(
		("computer", "computer_ask_first", "computer_sites_mode", "computer_sites"),
		{
			"computer": 1,
			"computer_ask_first": 1,
			"computer_sites_mode": "zz-cmode",
			"computer_sites": "zz-c.example",
		},
		None,
	),
	(
		("sync_status", "sync_error", "sync_error_message", "synced_at"),
		{"sync_status": "Failed", "sync_error": "zz-sync-error", "sync_error_message": "zz-sync-msg"},
		None,
	),
	(
		(
			"schedule_enabled",
			"schedule_frequency",
			"schedule_weekday",
			"schedule_day_of_month",
			"schedule_time",
			"schedule_prompt",
			"next_run_at",
		),
		{"schedule_enabled": 1, "schedule_prompt": "zz-schedule-prompt"},
		None,
	),
	(
		("last_run_at", "last_run_status", "last_run_error", "last_run_message", "last_run_conversation"),
		{"last_run_message": "zz-last-run", "last_run_conversation": "zz-conversation"},
		None,
	),
)

ROUTINE_CASES = (
	(("title",), {"title": "Mark title"}, {"title": "Mark title"}),
	(("agent", "routine_owner"), {"agent": "zz-agent-row", "routine_owner": "zz-owner"}, None),
	(("enabled",), {"enabled": 1}, None),
	(("ask_first",), {"ask_first": 1}, {"ask_first": True}),
	(("deliver_to_group",), {"deliver_to_group": "zz-group-title"}, None),
	(
		("needs_fix", "failed_runs", "version", "next_run_at", "trigger_state"),
		{"needs_fix": "zz-needs-fix", "failed_runs": 3, "version": 7, "trigger_state": "zz-trigger-state"},
		None,
	),
	(
		("trigger_type",),
		{"trigger_type": "schedule", "cron": "0 9 * * 1"},
		{"trigger": {"type": "schedule", "cron": "0 9 * * 1"}},
	),
	(
		("cron",),
		{"trigger_type": "schedule", "cron": "30 7 * * 1-5"},
		{"trigger": {"type": "schedule", "cron": "30 7 * * 1-5"}},
	),
	(
		("timezone", "skip_holidays"),
		{"trigger_type": "schedule", "cron": "0 9 * * *", "timezone": "Asia/Kolkata", "skip_holidays": 1},
		{
			"trigger": {
				"type": "schedule",
				"cron": "0 9 * * *",
				"timezone": "Asia/Kolkata",
				"skip_holidays": 1,
			}
		},
	),
	(("holiday_list",), "holiday", None),  # its own test: a problem until it is a question
	(
		("event_doctype", "event"),
		{"trigger_type": "document_event", "event_doctype": "ToDo", "event": "after_insert"},
		{"trigger": {"type": "document_event", "event_doctype": "ToDo", "event": "after_insert"}},
	),
	(
		("event_condition",),
		{
			"trigger_type": "document_event",
			"event_doctype": "ToDo",
			"event": "on_update",
			"event_condition": '{"status": "Open"}',
		},
		{
			"trigger": {
				"type": "document_event",
				"event_doctype": "ToDo",
				"event": "on_update",
				"event_condition": '{"status": "Open"}',
			}
		},
	),
	(("trigger_config",), {"trigger_config": '{"app": "zz-app", "fields": ["zz-field"]}'}, None),
	(
		("webhook_id", "webhook_secret_hash"),
		{"webhook_id": "zz-hook-id", "webhook_secret_hash": "zz-secret-hash"},
		None,
	),
	(
		("max_items", "max_model_calls"),
		{"max_items": 25, "max_model_calls": 4},
		{"max_items": 25, "max_model_calls": 4},
	),
	(("golden_json",), {"golden_json": '{"zz-golden": 1}'}, None),
	(
		("steps",),
		{"steps": [frappe._dict(NOTIFY)]},
		{
			"steps": [
				{
					"step": "notify.owner",
					"label": "",
					"out": "",
					"params": {"template": "Your digest is ready."},
				}
			]
		},
	),
)


class TemplateCase(UserAgentCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete(TEMPLATE)
		frappe.db.delete(ACCESS)
		frappe.db.delete(ROUTINE)
		from jarvis.permissions import ensure_jarvis_admin_role

		ensure_jarvis_admin_role()
		if not frappe.db.exists("Role", READER_ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": READER_ROLE, "desk_access": 1}).insert(
				ignore_permissions=True
			)
		_ensure_user(STRANGER, ["Jarvis User"])
		_ensure_user(ROLE_READER, ["Jarvis User", READER_ROLE])
		_ensure_user(SM_USER, ["Jarvis User", "System Manager"])
		_ensure_user(ADMIN_OWNER, ["Jarvis User", "Jarvis Admin"])
		# The portable check reads real names of the site; a shared test site has many. Each test
		# that checks names sets them.
		self.names = self._start(patch("jarvis.agents.stacks.env.site_names", return_value=[]))

	# helpers

	def routine(self, agent: str, owner: str = OWNER, *, tried: bool = True, **values) -> str:
		fields = {"agent": agent, "title": "Weekly digest", "steps": [dict(NOTIFY)], **values}
		name = routine_store.save_routine(fields, owner=owner)
		if tried:
			self.finish_run(name)
		return name

	def finish_run(self, routine: str, version: int | None = None, status: str = "completed") -> None:
		doc = frappe.new_doc(RUN)
		doc.update(
			{
				"routine": routine,
				"routine_version": cint(frappe.db.get_value(ROUTINE, routine, "version"))
				if version is None
				else version,
				"run_user": frappe.db.get_value(ROUTINE, routine, "routine_owner"),
				"trigger": "dry_run",
				"status": status,
			}
		)
		doc.name = frappe.generate_hash(length=10)
		doc.db_insert()

	def make(self, owner: str = OWNER, *, agent=None, routines=None, **kwargs):
		agent = agent or self.make_agent(owner)
		if routines is None:
			routines = [self.routine(agent.name, owner)]
		values = {
			"template_name": "Collections watch",
			"summary": "Lists overdue invoices each week.",
			**kwargs,
		}
		with _as(owner):
			return store.save(owner, agent.name, routines=routines, **values)

	def share(self, name: str, rows: list, owner: str = OWNER):
		with _as(owner):
			return store.set_access(owner, name, sharing.SHARED, rows)

	def refused(self, call, exc=frappe.PermissionError) -> str:
		with self.assertRaises(exc) as raised:
			call()
		return str(raised.exception)


# --------------------------------------------------------------------------- #
# the strip table
# --------------------------------------------------------------------------- #
class TestStripTable(TemplateCase):
	def agent(self, **values) -> tuple[dict, strip.Built]:
		out = strip.Built(snapshot={})
		agent, skills = strip.strip_agent(_row(**values), out)
		out.snapshot = {"agent": agent, "skills": skills}
		return agent, out

	def routine_part(self, **values) -> tuple[dict, strip.Built]:
		out = strip.Built(snapshot={})
		routine = strip.strip_routine(_routine_row(**values), "r1", out)
		out.snapshot = {"routines": [routine]}
		return routine, out

	def assert_left_out(self, fields, values, snapshot):
		text = strip.canonical(snapshot)
		for value in values.values():
			if isinstance(value, str) and value.startswith(("zz-", "zz_", "site.zz", "agent-u-zz")):
				self.assertNotIn(value, text)
		self.assertFalse(set(fields) & _keys(snapshot), f"{fields} reached the snapshot")

	def test_every_agent_field_has_a_row(self):
		meta = frappe.get_meta(DOCTYPE)
		fields = {df.fieldname for df in meta.fields if df.fieldtype not in _LAYOUT}
		ruled = {f for rule in strip.AGENT_RULES for f in rule.fields}
		self.assertEqual(fields - ruled, set(), "a new agent field needs a row in the strip table")
		self.assertEqual({tuple(r.fields) for r in strip.AGENT_RULES}, {c[0] for c in AGENT_CASES})

	def test_every_routine_field_has_a_row(self):
		meta = frappe.get_meta(ROUTINE)
		fields = {df.fieldname for df in meta.fields if df.fieldtype not in _LAYOUT}
		ruled = {f for rule in strip.ROUTINE_RULES for f in rule.fields}
		self.assertEqual(fields - ruled, set(), "a new routine field needs a row in the strip table")
		self.assertEqual({tuple(r.fields) for r in strip.ROUTINE_RULES}, {c[0] for c in ROUTINE_CASES})

	def test_agent_rows(self):
		for fields, values, expected in AGENT_CASES:
			if isinstance(values, str):
				continue  # a row with its own test below
			with self.subTest(row=fields):
				agent, out = self.agent(**values)
				if expected is None:
					self.assert_left_out(fields, values, out.snapshot)
				else:
					for key, value in expected.items():
						self.assertEqual(agent[key], value)

	def test_tools_only_for_a_custom_agent(self):
		agent, _out = self.agent(ability_level="Can make changes", tools_json='["get_list"]')
		self.assertNotIn("tools", agent)

	def test_connector_actions_keep_the_app_key_only(self):
		connector = frappe.new_doc("Jarvis Connector")
		connector.update({"key": "zzapp", "label": "Zz", "scope": "Personal", "enabled": 1})
		connector.name = f"zz-conn-{frappe.generate_hash(length=8)}"
		connector.db_insert()
		agent, out = self.agent(
			connector_actions=[frappe._dict(connector=connector.name, action="list_issues")]
		)
		self.assertEqual(agent["connector_actions"], [{"app": "zzapp", "action": "list_issues"}])
		self.assertNotIn(connector.name, strip.canonical(out.snapshot))

	def test_own_skills_keep_their_text_not_the_copy_link(self):
		_agent, out = self.agent(
			own_skills=[
				frappe._dict(
					skill_name="chase", description="When to chase", body="Steps.", copied_from="zz-copy"
				)
			]
		)
		self.assertEqual(
			out.snapshot["skills"], [{"name": "chase", "description": "When to chase", "body": "Steps."}]
		)
		self.assertNotIn("zz-copy", strip.canonical(out.snapshot))

	def test_money_cap_is_a_question_candidate(self):
		_agent, out = self.agent(money_cap=50000)
		self.assertIn({"where": "agent.money_cap", "value": 50000.0}, out.candidates)

	def test_stripped_lines_say_what_was_left_out(self):
		_agent, out = self.agent(
			company_notes="zz-notes",
			stack_pins=[frappe._dict(stack="zz-stack-row", stack_id="site.collections")],
			telegram_bot_token="*****",
			test_questions='["zz"]',
			access=[frappe._dict(principal_type="User", principal="zz")],
		)
		lines = " ".join(out.stripped)
		for words in ("Company notes", "site.collections", "Telegram", "test questions", "Sharing"):
			self.assertIn(words, lines)
		self.assertNotIn("zz-notes", lines)
		# A plain agent leaves no line (defaults such as Private or the browser mode say nothing).
		_agent, plain = self.agent()
		self.assertEqual(plain.stripped, [])

	def test_routine_rows(self):
		for fields, values, expected in ROUTINE_CASES:
			if isinstance(values, str):
				continue
			with self.subTest(row=fields):
				routine, out = self.routine_part(**values)
				if expected is None:
					self.assert_left_out(fields, values, out.snapshot)
				else:
					for key, value in expected.items():
						self.assertEqual(routine[key], value)

	def test_other_start_kinds_become_manual(self):
		for kind in ("webhook", "state_reached", "app_event"):
			with self.subTest(kind=kind):
				routine, out = self.routine_part(trigger_type=kind, cron="0 9 * * *", event_doctype="ToDo")
				self.assertEqual(routine["trigger"], {"type": "manual"})
				self.assertTrue(any(kind in line for line in out.stripped))

	def test_cron_is_a_question_candidate(self):
		_routine, out = self.routine_part(trigger_type="schedule", cron="0 9 * * 1")
		self.assertIn({"where": "routines.r1.trigger.cron", "value": "0 9 * * 1"}, out.candidates)

	def test_holiday_list_is_a_problem_until_it_is_a_question(self):
		routine, _out = self.routine_part(
			trigger_type="schedule", cron="0 9 * * 1", holiday_list="zz-holidays"
		)
		snapshot = {"routines": [routine]}
		self.assertEqual(
			[p["where"] for p in strip.problems_of(snapshot)], ["routines.r1.trigger.holiday_list"]
		)
		routine["trigger"]["holiday_list"] = "{{ask.holidays}}"
		self.assertEqual(strip.problems_of(snapshot), [])

	def test_routine_lines(self):
		_routine, out = self.routine_part(deliver_to_group="zz-group", trigger_config='{"app": "x"}')
		lines = " ".join(out.stripped)
		self.assertIn("Telegram group", lines)
		self.assertIn("start settings", lines)
		self.assertNotIn("zz-group", lines)

	# step settings (PARAM_RULES and the default KEEP)

	def params(self, step: str, params: dict) -> tuple[dict, strip.Built]:
		out = strip.Built(snapshot={})
		return strip.strip_params(step, params, "routines.r1.steps.1", out), out

	def problems(self, step: str, params: dict) -> list[str]:
		snapshot = {"routines": [{"key": "r1", "title": "T", "steps": [{"step": step, "params": params}]}]}
		return [p["where"] for p in strip.problems_of(snapshot)]

	def test_param_rows_have_cases(self):
		cases = {("limit", "settings"), ("filters",), ("to", "name"), ("defaults",)}
		self.assertEqual({tuple(r.fields) for r in strip.PARAM_RULES}, cases)

	def test_param_keep_row(self):
		params = {
			"doctype": "Sales Invoice",
			"fields": ["name", "customer"],
			"order_by": "due_date asc",
			"filters": {"status": "Overdue"},
		}
		kept, out = self.params("erp.list", params)
		self.assertEqual(kept, params)
		self.assertEqual(out.candidates, [])

	def test_param_unknown_setting_is_dropped(self):
		kept, _out = self.params("erp.list", {"doctype": "ToDo", "zz_secret": "zz-token"})
		self.assertEqual(kept, {"doctype": "ToDo"})
		kept, _out = self.params("zz.unknown_step", {"doctype": "ToDo"})
		self.assertEqual(kept, {})

	def test_param_limit_and_settings_rows(self):
		_kept, out = self.params("erp.list", {"doctype": "ToDo", "limit": 50})
		self.assertIn({"where": "routines.r1.steps.1.limit", "value": 50}, out.candidates)
		_kept, out = self.params(
			"code.method",
			{
				"method": "reorder_qty",
				"input_from": "x",
				"inputs": {},
				"keep": "all",
				"settings": {"days": 30},
			},
		)
		self.assertIn({"where": "routines.r1.steps.1.settings.days", "value": 30}, out.candidates)

	def test_param_filters_row(self):
		_kept, out = self.params(
			"erp.list",
			{
				"doctype": "Sales Invoice",
				"filters": {"outstanding_amount": [">", 50000], "due_date": ["<", "2026-12-01"]},
			},
		)
		self.assertEqual(
			{c["value"] for c in out.candidates}, {50000, "2026-12-01"}, "numbers and dates are candidates"
		)

	def test_param_to_and_name_rows(self):
		self.assertEqual(
			self.problems("erp.get", {"doctype": "ToDo", "name": "zz-todo-1"}), ["routines.r1.steps.1.name"]
		)
		self.assertEqual(self.problems("erp.get", {"doctype": "ToDo", "name": "{{ask.todo}}"}), [])
		self.assertEqual(self.problems("erp.send_email", {"to": "{{ask.address}}", "body_from": "x"}), [])
		self.assertEqual(self.problems("erp.send_email", {"to": "x"}), ["routines.r1.steps.1.to"])

	def test_param_defaults_row(self):
		params = {
			"doctype": "ToDo",
			"values_from": "x",
			"defaults": {"allocated_to": "zz@x.example", "priority": "High"},
		}
		self.assertEqual(
			self.problems("erp.create_draft", params), ["routines.r1.steps.1.defaults.allocated_to"]
		)
		params["defaults"]["allocated_to"] = "{{person.email}}"
		self.assertEqual(self.problems("erp.create_draft", params), [])

	def test_run_time_placeholders_are_kept(self):
		params = {"doctype": "ToDo", "filters": {"date": "{{today}}", "owner": "{{person.email}}"}}
		kept, _out = self.params("erp.list", params)
		self.assertEqual(kept["filters"], params["filters"])


# --------------------------------------------------------------------------- #
# the allow-list
# --------------------------------------------------------------------------- #
class TestAllowList(TemplateCase):
	SNAPSHOT = {
		"format": 1,
		"zz_top": "zz-top",
		"agent": {
			"agent_name": "A",
			"telegram_bot_token": "zz-agent",
			"connector_actions": [{"app": "x", "action": "y", "account": "zz-account"}],
		},
		"skills": [
			{"name": "s", "description": "d", "body": "b", "copied_from": "zz-skill"},
			"zz-not-an-object",
		],
		"routines": [
			{
				"key": "r1",
				"title": "T",
				"webhook_secret_hash": "zz-routine",
				"trigger": {"type": "manual", "trigger_config": "zz-trigger"},
				"steps": [
					{
						"step": "notify.owner",
						"params": {"template": "Hi", "zz_param": "zz-param"},
						"run_state": "zz-step",
					}
				],
			}
		],
		"questions": [{"key": "q", "text": "Q?", "type": "text", "chat_id": "zz-question"}],
		"memory": ["zz-memory"],
		"runs": [{"zz": "zz-run"}],
	}

	def test_unknown_keys_are_dropped_at_every_level(self):
		cleaned = strip.clean(json.loads(json.dumps(self.SNAPSHOT)))
		text = strip.canonical(cleaned)
		self.assertNotIn("zz-", text)
		self.assertEqual(set(cleaned), set(strip.TOP_KEYS))
		self.assertEqual(cleaned["agent"]["connector_actions"], [{"app": "x", "action": "y"}])
		self.assertEqual(cleaned["routines"][0]["steps"][0]["params"], {"template": "Hi"})
		self.assertEqual(len(cleaned["skills"]), 1)

	def test_a_save_stores_only_allowed_keys(self):
		def fill(snapshot):
			snapshot["telegram_bot_token"] = "zz-top-token"
			snapshot["agent"]["company_notes"] = "zz-notes"
			snapshot["routines"][0]["webhook_id"] = "zz-hook"
			snapshot["routines"][0]["trigger"]["webhook_secret_hash"] = "zz-hash"
			snapshot["routines"][0]["steps"][0]["params"]["chat_id"] = "zz-chat"
			return snapshot

		doc = self.make(fill=fill)
		stored = frappe.db.get_value(TEMPLATE, doc.name, "snapshot_json")
		self.assertNotIn("zz-", stored)
		self.assertEqual(set(json.loads(stored)), set(strip.TOP_KEYS))


# --------------------------------------------------------------------------- #
# save
# --------------------------------------------------------------------------- #
class TestSave(TemplateCase):
	def test_save_makes_a_private_row(self):
		agent = self.make_agent()
		doc = self.make(agent=agent)
		row = frappe.db.get_value(TEMPLATE, doc.name, "*", as_dict=True)
		self.assertEqual(row.owner, OWNER)
		self.assertTrue(row.template_id.startswith("site."))
		self.assertEqual((row.origin, row.visibility, row.version, row.made_count), ("Site", "Private", 1, 0))
		self.assertEqual(row.framework_version, contract.FRAMEWORK_VERSION)
		self.assertEqual(row.source_agent, agent.agent_id)
		self.assertEqual(json.loads(row.lint_json), [])
		self.assertEqual(row.checksum, store.checksum(json.loads(row.snapshot_json)))
		self.assertEqual(
			row.checksum, hashlib.sha256(strip.canonical(json.loads(row.snapshot_json)).encode()).hexdigest()
		)
		snapshot = json.loads(row.snapshot_json)
		self.assertEqual(snapshot["agent"]["agent_name"], agent.agent_name)
		self.assertEqual([r["key"] for r in snapshot["routines"]], ["r1"])

	def test_save_again_raises_the_version(self):
		agent = self.make_agent()
		doc = self.make(agent=agent)
		with _as(OWNER):
			again = store.save(
				OWNER, agent.name, template_name="Collections watch", routines=[], name=doc.name
			)
		self.assertEqual((again.name, again.version), (doc.name, 2))
		self.assertEqual(json.loads(again.snapshot_json)["routines"], [])

	def test_only_the_owners_live_agent(self):
		agent = self.make_agent()
		with _as(OTHER):
			self.assertIn("not found", self.refused(lambda: store.save(OTHER, agent.name, template_name="X")))
		frappe.db.set_value(DOCTYPE, agent.name, "is_draft", 1)
		with _as(OWNER):
			self.refused(lambda: store.save(OWNER, agent.name, template_name="X"), frappe.ValidationError)

	def test_a_routine_needs_a_run_since_its_last_change(self):
		agent = self.make_agent()
		name = self.routine(agent.name, tried=False)
		self.finish_run(name, version=0)  # a run of an older version
		self.finish_run(name, status="failed")
		with _as(OWNER):
			message = self.refused(
				lambda: store.save(OWNER, agent.name, template_name="X", routines=[name]),
				frappe.ValidationError,
			)
		self.assertIn("Weekly digest", message)
		self.assertIn("has not finished a run since its last change. Try it first.", message)
		self.finish_run(name)
		self.make(agent=agent, routines=[name])

	def test_another_persons_routine_is_refused(self):
		agent = self.make_agent()
		theirs = self.routine(self.make_agent(OTHER).name, OTHER)
		with _as(OWNER):
			self.refused(lambda: store.save(OWNER, agent.name, template_name="X", routines=[theirs]))

	def test_caps(self):
		agent = self.make_agent()
		routines = [self.routine(agent.name, title=f"R{n}") for n in range(6)]
		with _as(OWNER):
			self.refused(
				lambda: store.save(OWNER, agent.name, template_name="X", routines=routines),
				frappe.ValidationError,
			)
			self.refused(
				lambda: store.save(OWNER, agent.name, template_name="x" * 141), frappe.ValidationError
			)
			self.refused(
				lambda: store.save(OWNER, agent.name, template_name="X", summary="s" * 201),
				frappe.ValidationError,
			)
		with patch.object(store, "MAX_PER_OWNER", 1):
			self.make(agent=agent, routines=[])
			with _as(OWNER):
				self.refused(lambda: store.save(OWNER, agent.name, template_name="Y"), frappe.ValidationError)

	def test_snapshot_size_cap(self):
		def big(snapshot):
			snapshot["skills"] = [
				{"name": f"s{n}", "description": "d", "body": "a" * 19000} for n in range(12)
			]
			return snapshot

		agent = self.make_agent()
		with _as(OWNER):
			message = self.refused(
				lambda: store.save(OWNER, agent.name, template_name="X", fill=big), frappe.ValidationError
			)
		self.assertIn("too big", message)
		self.assertFalse(frappe.db.exists(TEMPLATE, {"owner": OWNER}))

	def test_questions_must_match_their_placeholders(self):
		agent = self.make_agent()

		def ask(snapshot):
			snapshot["routines"][0]["steps"][0]["params"]["template"] = "Over {{ask.amount}} today."
			return snapshot

		question = {"key": "amount", "text": "Above which amount?", "type": "number", "default": 50000}
		routine = self.routine(agent.name)
		with _as(OWNER):
			# a placeholder with no question, then a question nobody uses
			self.refused(
				lambda: store.save(OWNER, agent.name, template_name="X", routines=[routine], fill=ask),
				frappe.ValidationError,
			)
			self.refused(
				lambda: store.save(OWNER, agent.name, template_name="X", questions=[question]),
				frappe.ValidationError,
			)
			doc = store.save(
				OWNER, agent.name, template_name="X", routines=[routine], fill=ask, questions=[question]
			)
		self.assertEqual(json.loads(doc.snapshot_json)["questions"][0]["key"], "amount")
		with _as(OWNER):
			six = [{**question, "key": f"q{n}"} for n in range(6)]
			self.refused(
				lambda: store.save(OWNER, agent.name, template_name="X", questions=six),
				frappe.ValidationError,
			)

	def test_a_finding_blocks_the_save(self):
		agent = self.make_agent()

		def mail(snapshot):
			snapshot["agent"]["instructions"] = "Copy ravi@example.com on each reminder."
			return snapshot

		with _as(OWNER):
			message = self.refused(
				lambda: store.save(OWNER, agent.name, template_name="X", fill=mail), frappe.ValidationError
			)
		self.assertIn("Fix the template", message)


class TestPortableCheck(TemplateCase):
	"""The strict L6 check on every kind of text a template holds."""

	BASE = {
		"agent": {"agent_name": "Collections", "instructions": "Find overdue invoices."},
		"skills": [{"name": "chase", "description": "When to chase", "body": "Steps."}],
		"routines": [
			{
				"key": "r1",
				"title": "Digest",
				"trigger": {"type": "manual"},
				"steps": [{"step": "notify.owner", "params": {"template": "Ready."}}],
			}
		],
		"questions": [{"key": "amount", "text": "Above which amount?", "type": "number"}],
	}

	def found(self, change=None, *, name="Collections", summary="Chases invoices.", names=()):
		snapshot = json.loads(json.dumps(self.BASE))
		if change:
			change(snapshot)
		return store.findings(snapshot, name, summary, private_names=list(names))

	def test_a_clean_template_has_no_finding(self):
		self.assertEqual(self.found(), [])

	def test_each_text_is_checked(self):
		cases = {
			"agent.instructions": lambda s: s["agent"].update(instructions="Mail ravi@example.com."),
			"skills.1.body": lambda s: s["skills"][0].update(body="Call +91 98765 43210 first."),
			"routines.r1.steps.1.params.template": lambda s: s["routines"][0]["steps"][0]["params"].update(
				template="Chase SINV-2026-00012."
			),
			"questions.amount.text": lambda s: s["questions"][0].update(text="Ask @ravi_sales first?"),
			"agent.description": lambda s: s["agent"].update(description="token: " + "s" + "k-" + "a" * 24),
		}
		for where, change in cases.items():
			with self.subTest(where=where):
				self.assertEqual([f["where"] for f in self.found(change)], [where])
		self.assertEqual([f["where"] for f in self.found(summary="Mail ravi@example.com")], ["summary"])

	def test_a_real_name_of_the_site(self):
		found = self.found(
			lambda s: s["agent"].update(instructions="Chase Acme Traders first."), names=["Acme Traders"]
		)
		self.assertEqual([f["where"] for f in found], ["agent.instructions"])
		self.assertEqual(
			[f["where"] for f in self.found(name="Acme Traders watch", names=["Acme Traders"])],
			["template_name"],
		)

	def test_shapes_are_not_text(self):
		# a field list and a colour are not names, handles or numbers
		def shape(s):
			s["agent"]["avatar_color"] = "#bada55"
			s["routines"][0]["steps"][0]["params"]["fields"] = ["acme_traders"]

		self.assertEqual(self.found(shape, names=["Acme Traders"]), [])


# --------------------------------------------------------------------------- #
# who may see and change it
# --------------------------------------------------------------------------- #
class TestAccess(TemplateCase):
	def test_anyone_else_gets_the_missing_words(self):
		doc = self.make()
		for user in (OTHER, STRANGER, SM_USER):
			with self.subTest(user=user), _as(user):
				calls = {
					"read": lambda n: api.get_template(n),
					"set access": lambda n: api.set_template_access(n, "Private", []),
					"delete": lambda n: api.delete_template(n),
					"export": lambda n: api.export_template(n),
				}
				for what, call in calls.items():
					with self.subTest(what=what):
						theirs = self.refused(lambda c=call: c(doc.name))
						missing = self.refused(lambda c=call: c("zz-no-such-template"))
						self.assertEqual(theirs, missing)
						self.assertIn(sharing.NOT_FOUND, theirs)
				for odd in (None, 7, ["x"], {"name": doc.name}):
					self.refused(lambda o=odd: api.get_template(o))
				self.assertEqual(api.list_templates()["data"], [])
		self.assertTrue(frappe.db.exists(TEMPLATE, doc.name))

	def test_only_the_owner_writes(self):
		doc = self.make()
		with _as(OTHER):
			self.refused(lambda: store.set_access(OTHER, doc.name, sharing.SHARED, []))
			self.refused(lambda: store.delete(OTHER, doc.name))
		# Not even the owner writes past the store (Desk, REST, a data import).
		with _as(OWNER):
			row = frappe.get_doc(TEMPLATE, doc.name)  # to try a save outside the store
			row.summary = "Changed on the desk."
			self.refused(row.save)
			self.refused(
				lambda: frappe.get_doc(
					{"doctype": TEMPLATE, "template_name": "Desk", "snapshot_json": "{}"}
				).insert()
			)

	def test_shared_with_a_person(self):
		doc = self.make()
		self.share(doc.name, [{"principal_type": "User", "principal": OTHER}])
		with _as(OTHER):
			cards = api.list_templates()["data"]
			view = api.get_template(doc.name)["data"]
			self.refused(lambda: api.set_template_access(doc.name, "Private", []))
			self.refused(lambda: api.delete_template(doc.name))
		self.assertEqual([(c["name"], c["mine"]) for c in cards], [(doc.name, False)])
		for owner_only in ("source_agent", "access", "findings"):
			self.assertNotIn(owner_only, view)
		self.assertEqual(view["agent"]["agent_name"], "Overdue invoices")
		self.assertFalse(sharing.may_edit(doc.name, OTHER))
		with _as(STRANGER):
			self.refused(lambda: api.get_template(doc.name))

	def test_shared_with_a_role(self):
		doc = self.make()
		self.share(doc.name, [{"principal_type": "Role", "principal": READER_ROLE}])
		self.assertTrue(sharing.may_read(doc.name, ROLE_READER))
		self.assertFalse(sharing.may_edit(doc.name, ROLE_READER))
		self.assertFalse(sharing.may_read(doc.name, OTHER))
		with _as(ROLE_READER):
			self.assertEqual(api.get_template(doc.name)["data"]["name"], doc.name)
			self.refused(lambda: api.delete_template(doc.name))

	def test_unshare_takes_it_away(self):
		doc = self.make()
		self.share(doc.name, [{"principal_type": "User", "principal": OTHER}])
		with _as(OWNER):
			store.set_access(OWNER, doc.name, sharing.PRIVATE, [])
		self.assertFalse(sharing.may_read(doc.name, OTHER))

	def test_site_wide_sharing_needs_a_jarvis_admin(self):
		doc = self.make()
		for role in sorted(sharing.SITE_WIDE_ROLES):
			if not frappe.db.exists("Role", role):
				continue
			with self.subTest(role=role):
				message = self.refused(
					lambda r=role: self.share(doc.name, [{"principal_type": "Role", "principal": r}])
				)
				self.assertIn("Jarvis admin", message)
		mine = self.make(ADMIN_OWNER)
		self.share(mine.name, [{"principal_type": "Role", "principal": "Jarvis User"}], owner=ADMIN_OWNER)
		self.assertTrue(sharing.may_read(mine.name, OTHER))
		self.assertFalse(sharing.may_edit(mine.name, OTHER))

	def test_never_share_targets_and_duplicates(self):
		doc = self.make()
		for rows in (
			[{"principal_type": "Role", "principal": "All"}],
			[{"principal_type": "User", "principal": "Guest"}],
			[{"principal_type": "User", "principal": OTHER}, {"principal_type": "User", "principal": OTHER}],
			[{"principal_type": "Role", "principal": "No Such Role"}],
		):
			with self.subTest(rows=rows):
				self.refused(
					lambda r=rows: self.share(doc.name, r), (frappe.ValidationError, frappe.PermissionError)
				)

	def test_query_conditions_match_has_permission(self):
		private = self.make()
		shared = self.make(template_name="Shared watch")
		self.share(shared.name, [{"principal_type": "User", "principal": OTHER}])
		names = (private.name, shared.name)
		for user in (OWNER, OTHER, STRANGER, SM_USER, "Administrator"):
			condition = sharing.query_conditions(user)
			selected = set(
				frappe.db.sql(f"select name from `tab{TEMPLATE}` where {condition or '1=1'}", pluck="name")
			) & set(names)
			for name in names:
				row = frappe.get_doc(TEMPLATE, name)  # to hand the hook the row
				with self.subTest(user=user, template=name):
					self.assertEqual(sharing.has_permission(row, "read", user), name in selected)
					self.assertEqual(
						sharing.has_permission(row, "write", user), user in (OWNER, "Administrator")
					)
		self.assertEqual(sharing.query_conditions("Administrator"), "")

	def test_hooks_are_registered(self):
		self.assertIn(TEMPLATE, frappe.get_hooks("has_permission"))
		self.assertIn(TEMPLATE, frappe.get_hooks("permission_query_conditions"))


# --------------------------------------------------------------------------- #
# copy only: made agents
# --------------------------------------------------------------------------- #
class TestMadeAgents(TemplateCase):
	def made(self, template) -> str:
		with _as(OTHER):
			doc = frappe.get_doc(
				{
					"doctype": DOCTYPE,
					"agent_name": "From a template",
					"instructions": "Find overdue invoices.",
					"tools_json": '["get_list", "get_doc"]',
					"template_id": template.template_id,
					"template_version": template.version,
				}
			)
			doc.flags.template_stamp = True
			doc.insert()
		return doc.name

	def test_the_stamp_is_written_once(self):
		template = self.make()
		name = self.made(template)
		self.assertEqual(
			frappe.db.get_value(DOCTYPE, name, ["template_id", "template_version"]), (template.template_id, 1)
		)
		with _as(OTHER):
			doc = frappe.get_doc(DOCTYPE, name)  # to try changing the stamp
			doc.template_id, doc.template_version = "site.other", 9
			doc.save()
		self.assertEqual(
			frappe.db.get_value(DOCTYPE, name, ["template_id", "template_version"]), (template.template_id, 1)
		)
		plain = self.make_agent(OTHER, template_id="site.zz", template_version=3)
		self.assertIsNone(plain.template_id)
		self.assertFalse(plain.template_version)

	def test_a_template_change_or_delete_never_touches_a_made_agent(self):
		template = self.make()
		name = self.made(template)
		before = frappe.db.get_value(DOCTYPE, name, "*", as_dict=True)
		with _as(OWNER):
			store.save(OWNER, self._agent_of(template), template_name="X", routines=[], name=template.name)
			store.delete(OWNER, template.name)
		self.assertFalse(frappe.db.exists(TEMPLATE, template.name))
		after = frappe.db.get_value(DOCTYPE, name, "*", as_dict=True)
		for field in ("instructions", "template_id", "template_version", "modified", "agent_name"):
			self.assertEqual(after[field], before[field])

	def _agent_of(self, template) -> str:
		return frappe.db.get_value(DOCTYPE, {"agent_id": template.source_agent}, "name")

	def test_record_made(self):
		template = self.make()
		store.record_made(template.name)
		store.record_made(template.name)
		self.assertEqual(frappe.db.get_value(TEMPLATE, template.name, "made_count"), 2)


# --------------------------------------------------------------------------- #
# export and the endpoint shapes
# --------------------------------------------------------------------------- #
class TestApi(TemplateCase):
	CARD = {
		"name",
		"template_id",
		"template_name",
		"summary",
		"origin",
		"visibility",
		"version",
		"made_count",
		"framework_version",
		"mine",
		"owner",
		"by",
		"counts",
	}

	def test_list_and_get_shapes(self):
		doc = self.make()
		with _as(OWNER):
			listed = api.list_templates()
			got = api.get_template(doc.name)
		self.assertEqual(set(listed), {"ok", "data"})
		self.assertTrue(listed["ok"])
		self.assertEqual(set(listed["data"][0]), self.CARD)
		self.assertEqual(listed["data"][0]["counts"], {"skills": 0, "routines": 1, "questions": 0})
		self.assertTrue(got["ok"])
		self.assertEqual(
			set(got["data"]),
			self.CARD
			| {"agent", "skills", "routines", "questions", "stripped", "source_agent", "access", "findings"},
		)

	def test_set_access_and_delete_shapes(self):
		doc = self.make()
		with _as(OWNER):
			shared = api.set_template_access(
				doc.name, "Shared", json.dumps([{"principal_type": "User", "principal": OTHER}])
			)
			self.assertEqual(shared["data"]["visibility"], "Shared")
			self.assertEqual(shared["data"]["access"], [{"principal_type": "User", "principal": OTHER}])
			self.assertEqual(api.delete_template(doc.name), {"ok": True, "data": {"name": doc.name}})
		self.assertFalse(frappe.db.exists(TEMPLATE, doc.name))

	def test_export_is_the_portable_form_for_a_system_manager(self):
		doc = self.make()
		with _as(OWNER):
			self.assertIn("System Manager", self.refused(lambda: api.export_template(doc.name)))
		self.share(doc.name, [{"principal_type": "User", "principal": SM_USER}])
		with _as(SM_USER):
			out = api.export_template(doc.name)
		self.assertTrue(out["ok"])
		data = out["data"]
		self.assertEqual(
			set(data),
			{
				"format",
				"template_id",
				"template_name",
				"summary",
				"version",
				"framework_version",
				"checksum",
				"snapshot",
			},
		)
		self.assertEqual(data["checksum"], store.checksum(data["snapshot"]))
		text = json.dumps(data)
		for private in (OWNER, SM_USER, doc.source_agent, "access", "lint_json", "made_count"):
			self.assertNotIn(private, text)

	def test_switched_off_site_lists_nothing(self):
		self.make()
		self.flag(False)
		with _as(OWNER):
			self.assertEqual(api.list_templates(), {"ok": True, "data": []})
