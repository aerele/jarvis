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
- The review fixes (plans/2026-12-06-build-waves/S1-template-storage-review.md, F1 to F12): one
  test class per finding at the end. Concurrency is shown as far as one connection can show it:
  the id format, a clash retried, no id given twice, and the lock calls being made.

Nothing is committed."""

from __future__ import annotations

import hashlib
import json
import re
from unittest.mock import patch

import frappe
from frappe.utils import cint

from jarvis.agents import contract, routine_store
from jarvis.agents.site_templates import api, sharing, store, strip
from jarvis.agents.stacks import env as stacks_env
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
EMPTY_ROLE = "Tpl Test Nobody"
DISABLED_ROLE = "Tpl Test Off"
PLAIN = "tpl-plain@example.com"  # a System User with no Jarvis role
LEAVER = "tpl-leaver@example.com"  # a Jarvis user each test may switch off
WEB_USER = "tpl-web@example.com"  # a Website User
NOTIFY = {"step_no": 1, "step": "notify.owner", "params_json": '{"template": "Your digest is ready."}'}
_LAYOUT = ("Section Break", "Column Break", "Tab Break")
# The real ``site_names`` (each test patches it; L7 checks the real one).
_REAL_SITE_NAMES = stacks_env.site_names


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
		teammates_mode="Only these",
		teammates_json="",
		can_be_asked=1,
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
	(("thinking_level",), {"thinking_level": "high"}, None),
	(
		("memory_enabled", "web_enabled", "files_enabled", "routines_enabled"),
		{"memory_enabled": 0, "web_enabled": 1, "files_enabled": 0, "routines_enabled": 1},
		{"memory_enabled": 0, "web_enabled": 1, "files_enabled": 0, "routines_enabled": 1},
	),
	(("apps",), {"apps": [frappe._dict(app_key="gmail", added_by="zz-added-by")]}, {"apps": ["gmail"]}),
	(("apps_enabled",), {"apps_enabled": 1}, None),
	(("email_enabled",), {"email_enabled": 1}, None),
	(("teammates_mode",), {"teammates_mode": "Any agent I can use"}, None),
	# The list becomes slots in ``build`` (``find_slots``); a bare strip of the row never copies a row name.
	(("teammates_json",), {"teammates_json": '["zz-agent-row"]'}, None),
	(("can_be_asked",), {"can_be_asked": 0}, {"can_be_asked": 0}),
	(("connector_actions",), "connector", None),  # its own test: needs a connector row
	(("money_cap",), {"money_cap": 50000}, {"money_cap": 50000.0}),
	(("own_skills",), "skills", None),  # its own test: skills go to the top level
	(("skills_json",), {"skills_json": '["zz-old-skill"]'}, None),
	(
		("stack_pins",),
		{
			"stack_pins": [
				frappe._dict(stack="aerele.zz-stack", stack_id="aerele.zz-stack", version="1.2.0", enabled=1)
			]
		},
		{"stacks": [{"id": "aerele.zz-stack", "version": "1.2.0"}]},
	),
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
		("computer", "computer_ask_first", "computer_in_routines", "computer_sites_mode", "computer_sites"),
		{
			"computer": 1,
			"computer_ask_first": 1,
			"computer_in_routines": 1,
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
		("work_parts", "needs_practice", "practice_json"),
		{"needs_practice": 1, "practice_json": '{"routines": [{"routine": "zz-practice-routine"}]}'},
		None,
	),
	(
		("suggested_routines", "routine_suggestion_state"),
		{"suggested_routines": '[{"title": "zz-suggested-routine"}]', "routine_suggestion_state": "shown"},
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
	(
		("apps_by_itself", "outside_seen_json"),
		{"apps_by_itself": 1, "outside_seen_json": "zz-outside-seen"},
		None,
	),
	(("ask_on_telegram",), {"ask_on_telegram": 0}, None),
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
		for role in (READER_ROLE, EMPTY_ROLE, DISABLED_ROLE, *sorted(sharing.SITE_WIDE_ROLES)):
			if not frappe.db.exists("Role", role):
				frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
					ignore_permissions=True
				)
		frappe.db.set_value("Role", DISABLED_ROLE, "disabled", 1)
		frappe.db.set_value("Role", EMPTY_ROLE, "disabled", 0)
		frappe.db.delete("Has Role", {"role": EMPTY_ROLE})
		_ensure_user(PLAIN, [])
		_ensure_user(LEAVER, ["Jarvis User"])
		frappe.db.set_value("User", LEAVER, "enabled", 1)
		if not frappe.db.exists("User", WEB_USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": WEB_USER,
					"first_name": "Tpl",
					"send_welcome_email": 0,
					"user_type": "Website User",
				}
			).insert(ignore_permissions=True)
		_ensure_user(STRANGER, ["Jarvis User"])
		_ensure_user(ROLE_READER, ["Jarvis User", READER_ROLE])
		_ensure_user(SM_USER, ["Jarvis User", "System Manager"])
		_ensure_user(ADMIN_OWNER, ["Jarvis User", "Jarvis Admin"])
		# The portable check reads real names of the site; a shared test site has many. Each test
		# that checks names sets them.
		self.names = self._start(patch("jarvis.agents.stacks.env.site_names", return_value=[]))
		# The share rate limit counts per person per minute in the cache: a minute of its own per
		# test, so tests never share a count.
		self._start(patch.object(api, "_minute", return_value=int(frappe.generate_hash(length=8), 16)))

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
			telegram_bot_token="*****",
			test_questions='["zz"]',
			access=[frappe._dict(principal_type="User", principal="zz")],
		)
		lines = " ".join(out.stripped)
		for words in ("Company notes", "Telegram", "test questions", "Sharing"):
			self.assertIn(words, lines)
		# F6: the lines go to every sharee: a count, never a stack id or row name.
		for private in ("zz-notes", "site.collections", "zz-stack-row"):
			self.assertNotIn(private, lines)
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
		cases = {("limit", "settings"), ("filters", "only_when"), ("to", "name"), ("defaults",)}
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

	def test_date_placeholders_are_kept_and_never_a_real_value(self):
		params = {
			"doctype": "ToDo",
			"filters": {
				"date": ["between", ["{{week_start}}", "{{today+3}}"]],
				"modified": ["<", "{{today-7}}"],
			},
		}
		kept, _out = self.params("erp.list", params)
		self.assertEqual(kept["filters"], params["filters"])
		from jarvis.agents.stacks import lint

		for text in ("{{today-7}}", "{{today+30}}", "{{week_start}}", "{{month_start}}"):
			with self.subTest(text=text):
				self.assertTrue(strip._is_run_time(text))
				self.assertEqual(lint.PLACEHOLDER_RE.sub(" ", text).strip(), "")
		self.assertFalse(strip._is_run_time("{{ask.days}}"))

	def test_a_template_question_can_give_the_days_of_a_date(self):
		"""The save check fills each question with its default (or a sample) and checks the steps:
		``{{today-{{ask.days}}}}`` becomes ``{{today-7}}``, and a default that is no valid
		number of days is refused when the template is saved."""
		routine = {
			"key": "r1",
			"title": "Old notes",
			"trigger": {"type": "manual"},
			"steps": [
				{
					"step": "erp.list",
					"out": "todos",
					"params": {
						"doctype": "ToDo",
						"fields": ["name"],
						"filters": {"modified": ["<", "{{today-{{ask.days}}}}"]},
					},
				}
			],
		}
		question = {
			"key": "days",
			"type": "number",
			"text": "How many days?",
			"default": 7,
			"min": 1,
			"max": 365,
		}
		store._check_routines([routine], [question])
		store._check_routines([routine], [{**question, "default": None}])  # the sample is min: 1
		with self.assertRaisesRegex(frappe.ValidationError, "date placeholder Jarvis does not know"):
			store._check_routines([routine], [{**question, "default": 4000, "max": 5000}])

	def nested_days(self, **question):
		routine = {
			"key": "r1",
			"title": "Old notes",
			"trigger": {"type": "manual"},
			"steps": [
				{
					"step": "erp.list",
					"out": "todos",
					"params": {
						"doctype": "ToDo",
						"fields": ["name"],
						"filters": {"modified": ["<", "{{today-{{ask.days}}}}"]},
					},
				}
			],
		}
		return [routine], [{"key": "days", "text": "How many days?", **question}]

	def test_a_nested_date_is_checked_with_every_answer_the_person_may_give(self):
		"""W41 F4: one sample answer passed a template whose other legal answers failed at make time."""
		ok = [
			{"type": "number", "min": 0, "max": 3650, "default": 7},
			{"type": "number", "min": 1, "default": 7},  # no max: checked up to 3650
			{"type": "number", "default": 7},  # no min or max: 0 to 3650
			{"type": "choice", "choices": ["7", "30", "365"]},
		]
		for question in ok:
			with self.subTest(ok=question):
				store._check_routines(*self.nested_days(**question))
		bad = [
			{"type": "number", "min": 1, "max": 5000, "default": 7},  # a legal answer of 5000
			{"type": "number", "min": -5, "max": 30, "default": 7},  # a legal answer of -5
			{"type": "number", "min": 0.5, "max": 30, "default": 7},  # not a whole number
			{"type": "choice", "choices": ["7", "30 days"]},  # the second one only
			{"type": "choice", "choices": ["30", "007"]},
			{"type": "choice", "choices": ["7", "4000"]},
		]
		for question in bad:
			with (
				self.subTest(bad=question),
				self.assertRaisesRegex(frappe.ValidationError, "date placeholder Jarvis does not know"),
			):
				store._check_routines(*self.nested_days(**question))

	def test_only_a_question_inside_a_date_is_tried_with_more_answers(self):
		(routine,), questions = self.nested_days(type="number", min=1, max=5000, default=7)
		routine["steps"][0]["params"]["filters"] = {"description": "{{ask.days}}"}
		store._check_routines([routine], questions)  # not a date: the sample is enough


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
			self.assertIn(
				"A template can hold at most 5 routines.",
				self.refused(
					lambda: store.save(OWNER, agent.name, template_name="X", routines=routines),
					frappe.ValidationError,
				),
			)
			self.assertIn(
				"The name can be at most 140 characters.",
				self.refused(
					lambda: store.save(OWNER, agent.name, template_name="x" * 141), frappe.ValidationError
				),
			)
			# 140 is still fine: the cap is the 141st character, not one before it.
			store.save(OWNER, agent.name, template_name="x" * 140)
			self.assertIn(
				"The summary can be at most 200 characters.",
				self.refused(
					lambda: store.save(OWNER, agent.name, template_name="X", summary="s" * 201),
					frappe.ValidationError,
				),
			)
		frappe.db.delete(TEMPLATE)
		with patch.object(store, "MAX_PER_OWNER", 1):
			self.make(agent=agent, routines=[])
			with _as(OWNER):
				message = self.refused(
					lambda: store.save(OWNER, agent.name, template_name="Y"), frappe.ValidationError
				)
		self.assertIn("You can have at most 1 templates. Delete one to make room.", message)
		self.assertEqual(frappe.db.count(TEMPLATE, {"owner": OWNER}), 1)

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
		from jarvis.jarvis.doctype.jarvis_agent_template import jarvis_agent_template as controller

		doc = self.make()
		with _as(OTHER):
			for call in (
				lambda: store.set_access(OTHER, doc.name, sharing.SHARED, []),
				lambda: store.delete(OTHER, doc.name),
				lambda: store.save(OTHER, self.make_agent(OTHER).name, template_name="X", name=doc.name),
			):
				self.assertIn(sharing.NOT_FOUND, self.refused(call))
		# Not even the owner writes past the store (Desk, REST, a data import), nor deletes.
		with _as(OWNER):
			row = frappe.get_doc(TEMPLATE, doc.name)  # to try a save outside the store
			row.summary = "Changed on the desk."
			self.assertIn(controller.STORE_ONLY, self.refused(row.save))
			self.assertIn(
				controller.STORE_ONLY,
				self.refused(
					lambda: frappe.get_doc(
						{"doctype": TEMPLATE, "template_name": "Desk", "snapshot_json": "{}"}
					).insert()
				),
			)
			self.assertIn(
				controller.STORE_ONLY,
				self.refused(lambda: frappe.delete_doc(TEMPLATE, doc.name, ignore_permissions=True)),
			)
		self.assertEqual(frappe.db.get_value(TEMPLATE, doc.name, "summary"), doc.summary)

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
		self.assertEqual(len(sharing.SITE_WIDE_ROLES), 4)
		for role in sorted(sharing.SITE_WIDE_ROLES):  # setUp makes any that a site lacks
			with self.subTest(role=role):
				message = self.refused(
					lambda r=role: self.share(doc.name, [{"principal_type": "Role", "principal": r}])
				)
				self.assertIn(sharing.SITE_WIDE_REFUSED, message)
		self.assertEqual(frappe.db.count(ACCESS, {"parent": doc.name}), 0)
		mine = self.make(ADMIN_OWNER)
		self.share(mine.name, [{"principal_type": "Role", "principal": "Jarvis User"}], owner=ADMIN_OWNER)
		self.assertTrue(sharing.may_read(mine.name, OTHER))
		self.assertFalse(sharing.may_edit(mine.name, OTHER))

	def test_never_share_targets_and_duplicates(self):
		"""F11: one sentence for every target that cannot be added, whatever the reason."""
		doc = self.make()
		frappe.db.set_value("User", LEAVER, "enabled", 0)
		for kind, name in (
			("Role", "All"),
			("Role", "Zz No Such Role"),
			("Role", DISABLED_ROLE),
			("User", "Guest"),
			("User", "Administrator"),
			("User", "zz-nobody@example.com"),
			("User", LEAVER),  # disabled
			("User", PLAIN),  # no Jarvis access
			("User", WEB_USER),  # not a System User
		):
			with self.subTest(principal=name):
				message = self.refused(
					lambda k=kind, n=name: self.share(doc.name, [{"principal_type": k, "principal": n}])
				)
				self.assertIn(sharing.TARGET_REFUSED, message)
				self.assertNotIn(name, message)
		twice = [
			{"principal_type": "User", "principal": OTHER},
			{"principal_type": "User", "principal": OTHER},
		]
		self.assertIn(
			"is listed twice", self.refused(lambda: self.share(doc.name, twice), frappe.ValidationError)
		)
		self.assertEqual(frappe.db.count(ACCESS, {"parent": doc.name}), 0)

	def test_query_conditions_match_has_permission(self):
		private = self.make()
		shared = self.make(template_name="Shared watch")
		by_role = self.make(template_name="Role watch")
		self.share(
			shared.name,
			[{"principal_type": "User", "principal": OTHER}, {"principal_type": "User", "principal": LEAVER}],
		)
		self.share(by_role.name, [{"principal_type": "Role", "principal": READER_ROLE}])
		# A sharee who is switched off later reads nothing, on both paths.
		frappe.db.set_value("User", LEAVER, "enabled", 0)
		names = (private.name, shared.name, by_role.name)
		self.assertTrue(sharing.may_read(by_role.name, ROLE_READER))  # the parity covers a role sharee
		for user in (
			OWNER,
			OTHER,
			STRANGER,
			SM_USER,
			ROLE_READER,
			LEAVER,
			WEB_USER,
			"Guest",
			"Administrator",
		):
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
		from jarvis.jarvis.doctype.jarvis_agent_template import jarvis_agent_template as controller

		path = "jarvis.jarvis.doctype.jarvis_agent_template.jarvis_agent_template"
		for hook, doctype, fn in (
			("has_permission", TEMPLATE, controller.has_permission),
			("permission_query_conditions", TEMPLATE, controller.get_permission_query_conditions),
			("permission_query_conditions", ACCESS, controller.get_access_query_conditions),
		):
			with self.subTest(hook=hook, doctype=doctype):
				registered = frappe.get_hooks(hook).get(doctype) or []
				self.assertEqual(registered, [f"{path}.{fn.__name__}"])
				self.assertIs(frappe.get_attr(registered[0]), fn)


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
		skills_before = frappe.get_all(  # system context: a test reads the made agent's rows
			"Jarvis User Agent Skill", filters={"parent": name}, fields=["skill_name", "body"]
		)
		with _as(OWNER):
			store.save(
				OWNER,
				self._agent_of(template),
				template_name="X",
				summary="Changed.",
				routines=[],
				name=template.name,
			)
		# The change really happened (so the compare below can fail for its reason) ...
		changed = frappe.db.get_value(TEMPLATE, template.name, ["version", "summary"], as_dict=True)
		self.assertEqual((changed.version, changed.summary), (2, "Changed."))
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "*", as_dict=True), before)
		with _as(OWNER):
			store.delete(OWNER, template.name)
		self.assertFalse(frappe.db.exists(TEMPLATE, template.name))
		# ... and neither it nor the delete wrote to the made agent: every column is as it was.
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "*", as_dict=True), before)
		self.assertEqual(
			frappe.get_all(
				"Jarvis User Agent Skill", filters={"parent": name}, fields=["skill_name", "body"]
			),
			skills_before,
		)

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
		"may_export",
		"may_remove",
		"counts",
		"avatar",
		"module",
	}

	def test_list_and_get_shapes(self):
		doc = self.make()
		with _as(OWNER):
			listed = api.list_templates()
			got = api.get_template(doc.name)
		self.assertEqual(set(listed), {"ok", "data"})
		self.assertTrue(listed["ok"])
		self.assertEqual(set(listed["data"][0]), self.CARD)
		self.assertEqual(
			listed["data"][0]["counts"], {"stacks": 0, "skills": 0, "routines": 1, "questions": 0}
		)
		self.assertTrue(got["ok"])
		self.assertEqual(
			set(got["data"]),
			self.CARD
			| {
				"agent",
				"skills",
				"roles",
				"routines",
				"questions",
				"stripped",
				"residual",
				"warnings",
				"source_agent",
				"access",
				"findings",
				# w70-tplmail: the names the dialog shows for the agent's tools and apps
				"tool_groups",
				"apps",
			},
		)

	def test_card_flags_follow_the_endpoint_rules(self):
		# may_export and may_remove are the answers the export and remove endpoints would give
		# this person: System Manager exports, a Jarvis admin removes, the owner does neither.
		doc = self.make()
		self.share(doc.name, [{"principal_type": "User", "principal": SM_USER}])
		with _as(OWNER):
			card = api.list_templates()["data"][0]
		self.assertFalse(card["may_export"])
		self.assertFalse(card["may_remove"])
		with _as(SM_USER):
			card = api.list_templates()["data"][0]
			got = api.get_template(doc.name)["data"]
		self.assertTrue(card["may_export"])
		self.assertTrue(card["may_remove"])
		self.assertTrue(got["may_export"] and got["may_remove"])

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

	def test_rename_is_owner_only_and_keeps_the_snapshot(self):
		doc = self.make()
		before = frappe.db.get_value(
			TEMPLATE, doc.name, ["snapshot_json", "checksum", "version"], as_dict=True
		)
		self.share(doc.name, [{"principal_type": "User", "principal": OTHER}])
		with _as(OTHER):
			self.refused(lambda: api.rename_template(doc.name, "Stolen"))
		with _as(OWNER):
			out = api.rename_template(doc.name, "  Better name ")
		self.assertEqual(out["data"]["template_name"], "Better name")
		after = frappe.db.get_value(
			TEMPLATE, doc.name, ["snapshot_json", "checksum", "version"], as_dict=True
		)
		self.assertEqual(after, before)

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


# --------------------------------------------------------------------------- #
# the review fixes (S1-template-storage-review.md)
# --------------------------------------------------------------------------- #
def _user(principal: str) -> list:
	return [{"principal_type": "User", "principal": principal}]


def _role(principal: str) -> list:
	return [{"principal_type": "Role", "principal": principal}]


def _ids(doc) -> list:
	return frappe.get_all(ACCESS, filters={"parent": doc.name}, pluck="principal")  # system context: a test


class TestCanonicalNames(TemplateCase):
	"""F1: a principal is stored as its stored name; list and open use one rule."""

	def test_role_variants_are_stored_as_the_role(self):
		doc = self.make()
		# The database matches case and accents (utf8mb4_unicode_ci); the stored name is kept.
		for variant in (READER_ROLE.lower(), READER_ROLE.upper(), "Tpl Tést Readers"):
			with self.subTest(variant=variant):
				self.share(doc.name, _role(variant))
				self.assertEqual(_ids(doc), [READER_ROLE])
				with _as(ROLE_READER):
					self.assertIn(doc.name, [c["name"] for c in api.list_templates()["data"]])
					self.assertEqual(api.get_template(doc.name)["data"]["name"], doc.name)

	def test_user_variants_are_stored_as_the_user(self):
		doc = self.make()
		for variant in (OTHER.upper(), OTHER.title()):
			with self.subTest(variant=variant):
				self.share(doc.name, _user(variant))
				self.assertEqual(_ids(doc), [OTHER])
				with _as(OTHER):
					self.assertEqual([c["name"] for c in api.list_templates()["data"]], [doc.name])
					self.assertEqual(api.get_template(doc.name)["data"]["name"], doc.name)
		# The same person twice, in two cases, is a duplicate.
		twice = _user(OTHER) + _user(OTHER.upper())
		self.assertIn(
			"is listed twice", self.refused(lambda: self.share(doc.name, twice), frappe.ValidationError)
		)

	def test_a_site_wide_role_in_another_case_still_needs_an_admin(self):
		doc = self.make()
		for variant in ("jarvis user", "JARVIS USER", "Jarvís User"):
			with self.subTest(variant=variant):
				self.assertIn(
					sharing.SITE_WIDE_REFUSED, self.refused(lambda v=variant: self.share(doc.name, _role(v)))
				)
		self.assertEqual(_ids(doc), [])
		with _as(STRANGER):
			self.assertEqual(api.list_templates()["data"], [])

	def test_list_and_open_agree_on_a_row_stored_in_another_case(self):
		doc = self.make()
		self.share(doc.name, _user(OTHER))
		# A row written before this fix, or past the store, in another case: SQL matches it,
		# the Python rule does not. The list must not show what the open refuses.
		frappe.db.set_value(ACCESS, {"parent": doc.name}, "principal", OTHER.upper())
		with _as(OTHER):
			listed = doc.name in [c["name"] for c in api.list_templates()["data"]]
			try:
				api.get_template(doc.name)
				opened = True
			except frappe.PermissionError:
				opened = False
		self.assertEqual(listed, opened)


class TestAccessRowsListedAlone(TemplateCase):
	"""F2: ``Jarvis Agent Template Access`` asked for on its own, as another person."""

	def test_another_person_lists_no_access_row(self):
		doc = self.make()
		self.share(doc.name, _user(OTHER) + _user(SM_USER))
		with _as(OWNER):
			# Control: the call reaches the rows (the owner's own template).
			self.assertEqual(len(frappe.get_list(ACCESS, parent_doctype=TEMPLATE, fields=["name"])), 2)
		with _as(OTHER):  # a Jarvis User sharee: an if_owner role on the parent
			self.assertEqual(frappe.get_list(ACCESS, parent_doctype=TEMPLATE, fields=["name", "parent"]), [])
			self.assertEqual(frappe.client.get_list(ACCESS, parent=TEMPLATE, fields=["name"]), [])
		with _as(SM_USER):  # a System Manager sharee: no if_owner row, the parent's hook lets it in
			rows = frappe.get_list(
				ACCESS, parent_doctype=TEMPLATE, fields=["name", "parent", "principal_type", "principal"]
			)
			for row in rows:
				self.assertNotIn("principal", row)
				self.assertNotIn("principal_type", row)
			# Known limit (accepted, WAVES 2026-12-07): this Frappe version does not refuse a
			# FILTER on a permlevel 1 child field, so a System Manager sharee can still test
			# "is this person a sharee" by value. The values themselves never come back.
			probed = frappe.get_list(
				ACCESS,
				parent_doctype=TEMPLATE,
				filters={"principal": OTHER},
				fields=["name", "principal", "principal_type"],
			)
			for row in probed:
				self.assertNotIn("principal", row)
				self.assertNotIn("principal_type", row)

	def test_the_child_hook_selects_only_the_owners_rows(self):
		"""The hook the Frappe 15 list engine calls for the child table."""
		doc = self.make()
		self.share(doc.name, _user(OTHER))

		def selected(user):
			condition = sharing.access_query_conditions(user) or "1=1"
			return frappe.db.sql(f"select name from `tab{ACCESS}` where {condition}", pluck="name")

		self.assertEqual(len(selected(OWNER)), 1)
		self.assertEqual(selected(OTHER), [])
		self.assertEqual(sharing.access_query_conditions("Administrator"), "")

	def test_access_and_owner_fields_are_out_of_desk_reach(self):
		meta, child = frappe.get_meta(TEMPLATE), frappe.get_meta(ACCESS)
		for fieldname in ("access", "source_agent", "lint_json"):
			self.assertEqual(meta.get_field(fieldname).permlevel, 1, fieldname)
		for fieldname in ("principal_type", "principal"):
			self.assertEqual(child.get_field(fieldname).permlevel, 1, fieldname)
		self.assertFalse([p for p in meta.permissions if p.permlevel])
		# The store still writes and reads them (system context bypasses permlevels).
		doc = self.make()
		self.share(doc.name, _user(OTHER))
		self.assertEqual(_ids(doc), [OTHER])
		with _as(OWNER):
			view = api.get_template(doc.name)["data"]
		self.assertEqual(view["access"], _user(OTHER))
		self.assertTrue(view["source_agent"])
		# A System Manager sharee opening it in Desk does not get them.
		with _as(SM_USER):
			desk = frappe.get_doc(TEMPLATE, doc.name)  # to run the Desk read filter on it
			desk.apply_fieldlevel_read_permissions()
			for fieldname in ("access", "source_agent", "lint_json"):
				self.assertFalse(desk.get(fieldname), fieldname)


class TestShareLimits(TemplateCase):
	"""F3: a row cap, and an audience rule for roles."""

	def test_at_most_25_rows(self):
		doc = self.make()
		rows = [{"principal_type": "User", "principal": f"zz-{n}@example.com"} for n in range(26)]
		message = self.refused(lambda: self.share(doc.name, rows), frappe.ValidationError)
		self.assertIn("A template can be shared with at most 25 people and roles.", message)

	def test_a_role_that_reaches_more_than_the_cap_needs_an_admin(self):
		doc, mine = self.make(), self.make(ADMIN_OWNER)
		with patch.object(sharing, "MAX_AUDIENCE", 0):
			self.assertIn(
				sharing.SITE_WIDE_REFUSED, self.refused(lambda: self.share(doc.name, _role(READER_ROLE)))
			)
			self.share(doc.name, _user(OTHER))  # named people never count
			self.share(mine.name, _role(READER_ROLE), owner=ADMIN_OWNER)  # an admin may
		self.assertEqual(_ids(doc), [OTHER])
		self.assertEqual(_ids(mine), [READER_ROLE])

	def test_both_numbers_decide(self):
		with patch.object(sharing, "MAX_AUDIENCE", 10**6), patch.object(sharing, "MAX_AUDIENCE_SHARE", 0):
			self.assertTrue(sharing.reaches_too_many([READER_ROLE]))  # 1 of N is more than 0 of N
			self.assertFalse(sharing.reaches_too_many([EMPTY_ROLE]))  # nobody holds it
		with patch.object(sharing, "MAX_AUDIENCE", 10**6), patch.object(sharing, "MAX_AUDIENCE_SHARE", 1):
			self.assertFalse(sharing.reaches_too_many([READER_ROLE]))
			self.assertTrue(sharing.reaches_too_many(["Jarvis User"]))  # a site-wide role always

	def test_share_changes_are_rate_limited(self):
		doc = self.make()
		with patch.object(api, "SHARES_PER_MINUTE", 1), _as(OWNER):
			api.set_template_access(doc.name, "Private", [])
			message = self.refused(
				lambda: api.set_template_access(doc.name, "Private", []), frappe.TooManyRequestsError
			)
		self.assertIn("Too many changes. Wait a minute and try again.", message)

	def test_access_that_is_not_json_is_an_error(self):
		doc = self.make()
		self.share(doc.name, _user(OTHER))
		with _as(OWNER):
			for bad in ("not json", '{"principal": "x"}'):
				with self.subTest(bad=bad):
					message = self.refused(
						lambda b=bad: api.set_template_access(doc.name, "Shared", b), frappe.ValidationError
					)
					self.assertIn("The people to share with must be a list.", message)
		self.assertEqual(_ids(doc), [OTHER])  # never cleared


class TestShapesAndKeys(TemplateCase):
	"""F4: values the portable check skips are checked; keys are scanned."""

	BASE = TestPortableCheck.BASE
	found = TestPortableCheck.found

	def save_with(self, change, questions=()):
		# One agent for every case: an owner may have at most 5 agents.
		if not getattr(self, "_source", None):
			agent = self.make_agent()
			self._source = (agent, self.routine(agent.name))
		agent, routine = self._source

		def fill(snapshot):
			change(snapshot)
			return snapshot

		with _as(OWNER):
			return self.refused(
				lambda: store.save(
					OWNER, agent.name, template_name="X", routines=[routine], fill=fill, questions=questions
				),
				frappe.ValidationError,
			)

	def test_bad_shapes_are_refused(self):
		def ask(snapshot):
			snapshot["routines"][0]["steps"][0]["params"]["template"] = "Over {{ask.q}}."

		def question(**values):
			return [{"key": "q", "text": "Which?", "type": "number", **values}]

		cases = {
			"The agent's look must be a shape and a hex color.": (
				lambda s: s["agent"].update(avatar_color="Acme Traders"),
				(),
			),
			"The agent's apps must be a list of plain keys.": (
				lambda s: s["agent"].update(apps=["Acme Traders"]),
				(),
			),
			"Every routine needs its own key, r1 to r5.": (lambda s: s["routines"][0].update(key="ravi"), ()),
			"has a time zone that does not exist.": (
				lambda s: s["routines"][0]["trigger"].update(
					type="schedule", cron="0 9 * * 1", timezone="Ravi/Home"
				),
				(),
			),
			"starts on an event that does not exist.": (
				lambda s: s["routines"][0]["trigger"].update(
					type="document_event", event_doctype="ToDo", event="x"
				),
				(),
			),
			"A question's default must be an answer of its own type.": (ask, question(default="fifty")),
			"Only a number question has a lowest and a highest value.": (
				ask,
				[{"key": "q", "text": "Which?", "type": "text", "min": 1}],
			),
			"A record question cannot": (
				ask,
				[{"key": "q", "text": "Who?", "type": "link", "doctype": "Zz Nothing"}],
			),
			"A question says where it is used as a short list of places.": (
				ask,
				question(used_in=["routines r1 Acme Traders"]),
			),
		}
		for words, (change, questions) in cases.items():
			with self.subTest(words=words):
				message = self.save_with(change, questions)
				if words == "A record question cannot":
					self.assertIn("A record question needs a record type that exists on this site.", message)
				else:
					self.assertIn(words, message)
		link_default = [
			{"key": "q", "text": "Who?", "type": "link", "doctype": "User", "default": "x@example.com"}
		]
		self.assertIn(
			"A question's default must be an answer of its own type.", self.save_with(ask, link_default)
		)

	def test_a_shape_key_is_skipped_only_at_its_own_place(self):
		check = type(self).found

		def deep(s):
			params = s["routines"][0]["steps"][0]["params"]
			params["filters"] = {"doctype": "Call +91 98765 43210", "fields": ["Acme Traders"]}

		where = [f["where"] for f in check(self, deep, names=["Acme Traders"])]
		self.assertIn("routines.r1.steps.1.params.filters.doctype", where)
		self.assertIn("routines.r1.steps.1.params.filters.fields.1", where)

		def wrong_shape(s):
			s["routines"][0]["steps"][0]["params"]["fields"] = ["Acme Traders"]
			s["questions"][0]["doctype"] = "Acme Traders"

		where = [f["where"] for f in check(self, wrong_shape, names=["Acme Traders"])]
		self.assertIn("routines.r1.steps.1.params.fields.1", where)
		self.assertIn("questions.amount.doctype", where)

	def test_dict_keys_are_scanned(self):
		def key(s):
			s["routines"][0]["steps"][0]["params"]["filters"] = {"ravi@example.com": 1}

		found = self.found(key)
		self.assertEqual([f["where"] for f in found], ["routines.r1.steps.1.params.filters.ravi@example.com"])


class TestPortablePatterns(TemplateCase):
	"""F5: each pattern added to L6 finds one case and leaves two ordinary ones alone. The same
	patterns run in the stacks lint (``stacks/lint.py``)."""

	CASES = {
		"telegram bot token": (
			"Bot 123456789:" + "AA" + "Hdqwerty1234567890asdfghjklzxcvbn",
			("Call back at 10:30.", "Ratio 3:1 for each 2026:12 note."),
		),
		"stripe key": (
			"Use " + "s" + "k_live_" + "abcdEFGH1234.",
			("Keep the sk_ prefix list short.", "Set risk_level_high."),
		),
		"razorpay key": (
			"Key " + "rz" + "p_live_" + "ABCD1234efgh.",
			("Use Razorpay for refunds.", "rzp_ is a prefix."),
		),
		"google key": (
			"AI" + "za" + "SyA1234567890abcdefghijklmnopqrstuv",
			("AIza is a prefix.", "The Aizawl branch."),
		),
		"jwt": (
			"ey" + "JhbGciOiJIUzI1NiJ9.ey" + "JzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N",
			("eyJ starts a token.", "Use eye.drops.today."),
		),
		"slack webhook": (
			"https://hooks.slack.com/services/T000/B000/XXXXXXXXXXXXXXXX",
			("Post to Slack.", "Find hooks.slack.com/services/ in Settings."),
		),
		"key with a prefix": (
			"client_secret=abc123def456",
			("Ask for the password: never share it.", "Fill my_api_key: Settings later."),
		),
		"markdown key": (
			"**password**: hunter2x9",
			("**Password**: ask the owner.", "client_secret = make_hash(length=10)"),
		),
		"key in a web address": (
			"https://x.example/api?token=ab12cd34ef",
			("https://x.example/list?page=2", "https://x.example/?key=customer_name"),
		),
		"dotted phone": ("Call 555.123.4567.", ("Version 2026.12.06 is out.", "Pay 10.000.000 now.")),
		"bracketed phone": ("Call (555) 123-4567.", ("Do (1) 100 steps.", "On (2) 2026-12-06.")),
		"long number": ("Card 4111111111111111.", ("Total 1,000,000,000.", "Per ISO-8601 and SHA-256.")),
		"group chat id": ("Group -1001234567890.", ("Owe -1000000000.", "Step -100 back.")),
	}

	def found(self, text, names=()):
		return strip.portable_findings([("x", text)], list(names))

	def test_each_new_pattern(self):
		for what, (positive, negatives) in self.CASES.items():
			with self.subTest(what=what):
				self.assertTrue(self.found(positive), positive)
				for negative in negatives:
					self.assertEqual(self.found(negative), [], negative)

	def test_hidden_and_wide_characters_do_not_hide_a_value(self):
		for text in (
			"Mail ravi​@example.com.",  # zero-width space
			"Call ＋９１ ９８７６５ ４３２１０.",  # full width
			"Chase Acme  Traders first.",  # no-break space and two spaces
			"Chase Acme\nTraders first.",  # a line break
		):
			with self.subTest(text=text):
				self.assertTrue(self.found(text, names=["Acme  Traders"]), text)

	def test_literal_records_in_filters_and_defaults_are_problems(self):
		def where(step, params):
			snapshot = {
				"routines": [{"key": "r1", "title": "T", "steps": [{"step": step, "params": params}]}]
			}
			return [p["where"] for p in strip.problems_of(snapshot)]

		problems = {
			"routines.r1.steps.1.filters.allocated_to": {"allocated_to": "zz@x.example"},
			"routines.r1.steps.1.filters.owner": [["ToDo", "owner", "=", "zz@x.example"]],
			"routines.r1.steps.1.filters.reference_type": {"reference_type": ["in", ["Customer"]]},
		}
		for expected, filters in problems.items():
			with self.subTest(filters=filters):
				self.assertEqual(where("erp.list", {"doctype": "ToDo", "filters": filters}), [expected])
		for filters in (
			{"allocated_to": "{{person.email}}"},
			{"allocated_to": "{{ask.who}}"},
			{"allocated_to": ["is", "set"]},
			{"status": "Open", "date": [">", "2026-01-01"]},
		):
			with self.subTest(filters=filters):
				self.assertEqual(where("erp.list", {"doctype": "ToDo", "filters": filters}), [])
		nested = {"doctype": "User", "values_from": "x", "defaults": {"roles": [{"role": "Accounts User"}]}}
		self.assertEqual(where("erp.create_draft", nested), ["routines.r1.steps.1.defaults.roles.1.role"])

	def test_the_view_says_the_check_is_best_effort(self):
		doc = self.make()
		with _as(OWNER):
			view = api.get_template(doc.name)["data"]
		self.assertEqual(
			view["residual"],
			"Jarvis checks for names, numbers and secrets, but cannot catch everything. Read it before you share.",
		)


class TestDeleteLeavesNothing(TemplateCase):
	"""F7: a deleted template leaves no copy; a saved one keeps no history."""

	def test_delete_is_permanent(self):
		agent = self.make_agent()
		doc = self.make(agent=agent)
		self.share(doc.name, _user(OTHER))
		with _as(OWNER):
			store.save(OWNER, agent.name, template_name="Again", routines=[], name=doc.name)
		self.assertEqual(frappe.db.count("Version", {"ref_doctype": TEMPLATE, "docname": doc.name}), 0)
		with _as(OWNER):
			store.delete(OWNER, doc.name)
		self.assertFalse(frappe.db.exists(TEMPLATE, doc.name))
		self.assertFalse(frappe.db.exists(ACCESS, {"parent": doc.name}))
		self.assertFalse(
			frappe.db.exists("Deleted Document", {"deleted_doctype": TEMPLATE, "deleted_name": doc.name})
		)
		self.assertFalse(frappe.get_meta(TEMPLATE).track_changes)


class TestConcurrency(TemplateCase):
	"""F8, F9, F10: what one database connection can show."""

	ID_RE = re.compile(r"^site\.[a-z0-9-]+-[0-9a-f]{4}$")

	def test_id_format_and_no_other_template_is_read(self):
		other = self.make(OTHER, template_name="Collections watch")
		with patch.object(frappe, "get_all", wraps=frappe.get_all) as get_all:
			mine = self.make(template_name="Collections watch")
		self.assertRegex(mine.template_id, self.ID_RE)
		self.assertTrue(mine.template_id.startswith("site.collections-watch-"))
		self.assertNotEqual(mine.template_id, other.template_id)
		self.assertFalse([c for c in get_all.call_args_list if c.args and c.args[0] == TEMPLATE])

	def test_a_clash_tries_one_new_id(self):
		with patch.object(store, "id_suffix", side_effect=["aaaa", "aaaa", "bbbb"]):
			first = self.make()
			second = self.make()
		self.assertTrue(first.template_id.endswith("-aaaa"))
		self.assertTrue(second.template_id.endswith("-bbbb"))
		self.assertEqual(frappe.db.count(TEMPLATE, {"owner": OWNER}), 2)
		with patch.object(store, "id_suffix", return_value="aaaa"):
			message = self.refused(self.make, frappe.ValidationError)
		self.assertIn(store.CHANGED, message)

	def test_an_id_is_not_given_again_after_a_delete(self):
		agent = self.make_agent()
		first = self.make(agent=agent, routines=[])
		with _as(OWNER):
			store.delete(OWNER, first.name)
		again = self.make(agent=agent, routines=[])
		self.assertRegex(again.template_id, self.ID_RE)
		self.assertNotEqual(again.template_id, first.template_id)

	def test_writes_take_their_locks(self):
		agent = self.make_agent()
		with patch.object(store, "lock_owner", wraps=store.lock_owner) as owner_lock:
			doc = self.make(agent=agent, routines=[])
		owner_lock.assert_called_once_with(OWNER)
		for call in (
			lambda: store.set_access(OWNER, doc.name, sharing.PRIVATE, []),
			lambda: store.save(OWNER, agent.name, template_name="X", routines=[], name=doc.name),
		):
			with patch.object(store, "lock_template", wraps=store.lock_template) as lock, _as(OWNER):
				call()
			lock.assert_called_once_with(doc.name)
		with patch.object(frappe.db, "get_value", wraps=frappe.db.get_value) as get_value:
			store.lock_template(doc.name)
			store.lock_owner(OWNER)
		for call in get_value.call_args_list:
			self.assertTrue(call.kwargs.get("for_update"))

	def test_a_save_that_met_another_gets_one_sentence(self):
		doc = self.make()
		for error in (frappe.TimestampMismatchError, frappe.DuplicateEntryError):
			with self.subTest(error=error.__name__):
				with patch("frappe.model.document.Document.save", side_effect=error), _as(OWNER):
					message = self.refused(
						lambda: store.set_access(OWNER, doc.name, sharing.PRIVATE, []), frappe.ValidationError
					)
				self.assertIn("This template changed while you were saving. Try again.", message)


class TestReview12(TemplateCase):
	"""F12: takedown, DocPerm, escaped words, checksum, kept columns, size in bytes."""

	def test_a_jarvis_admin_takes_a_template_down(self):
		doc = self.make()
		self.share(doc.name, _user(OTHER))
		for user in (OWNER, OTHER, STRANGER):
			with self.subTest(user=user), _as(user):
				for name in (doc.name, "zz-no-such-template"):
					message = self.refused(lambda n=name: api.remove_template(n))
					self.assertIn("Only a Jarvis admin can take a template down.", message)
		with _as(ADMIN_OWNER):
			self.assertIn(sharing.NOT_FOUND, self.refused(lambda: api.remove_template("zz-no-such-template")))
			self.assertEqual(api.remove_template(doc.name), {"ok": True, "data": {"name": doc.name}})
		self.assertFalse(frappe.db.exists(TEMPLATE, doc.name))
		self.assertFalse(frappe.db.exists(ACCESS, {"parent": doc.name}))
		self.assertFalse(
			frappe.db.exists("Deleted Document", {"deleted_doctype": TEMPLATE, "deleted_name": doc.name})
		)

	def test_a_disabled_owners_template_can_still_be_taken_down(self):
		doc = self.make(LEAVER)
		self.share(doc.name, _user(OTHER), owner=LEAVER)
		frappe.db.set_value("User", LEAVER, "enabled", 0)
		with _as(LEAVER):
			self.assertIn(
				sharing.NOT_FOUND, self.refused(lambda: store.set_access(LEAVER, doc.name, "Private", []))
			)
		# F14: hidden from others while its owner is disabled (one constant flips this).
		self.assertEqual(sharing.may_read(doc.name, OTHER), not sharing.HIDE_WHEN_OWNER_DISABLED)
		with _as(SM_USER):
			store.remove(SM_USER, doc.name)
		self.assertFalse(frappe.db.exists(TEMPLATE, doc.name))

	def test_system_manager_cannot_share_mail_or_print(self):
		row = next(p for p in frappe.get_meta(TEMPLATE).permissions if p.role == "System Manager")
		self.assertEqual((row.share, row.email, row.print), (0, 0, 0))

	def test_words_in_refusals_are_escaped(self):
		def bad(snapshot):
			snapshot["routines"][0]["title"] = "<i>Digest</i>"
			snapshot["routines"][0]["trigger"] = {"type": "webhook"}
			return snapshot

		agent = self.make_agent()
		routine = self.routine(agent.name)
		with _as(OWNER):
			message = self.refused(
				lambda: store.save(OWNER, agent.name, template_name="X", routines=[routine], fill=bad),
				frappe.ValidationError,
			)
		self.assertIn("&lt;i&gt;Digest&lt;/i&gt;", message)
		self.assertNotIn("<i>", message)

	def test_a_changed_snapshot_is_damaged(self):
		doc = self.make()
		self.assertEqual(store.read_snapshot(doc.name)["format"], 1)
		stored = json.loads(frappe.db.get_value(TEMPLATE, doc.name, "snapshot_json"))
		stored["agent"]["instructions"] = "Something else."
		frappe.db.set_value(TEMPLATE, doc.name, "snapshot_json", strip.canonical(stored))
		self.assertIn(
			"This template is damaged and cannot be used.",
			self.refused(lambda: store.read_snapshot(doc.name), frappe.ValidationError),
		)

	def test_routines_are_read_with_kept_columns_only(self):
		agent = self.make_agent()
		name = self.routine(agent.name)
		frappe.db.set_value(
			ROUTINE,
			name,
			{
				"webhook_secret_hash": "zz-secret-hash",
				"golden_json": '{"zz": 1}',
				"trigger_state": "zz-state",
				"trigger_config": '{"app": "zz-app"}',
			},
		)
		(row,) = strip.read_routines(agent.name, OWNER, [name])
		for left_out in (
			"webhook_secret_hash",
			"golden_json",
			"trigger_state",
			"webhook_id",
			"routine_owner",
		):
			self.assertNotIn(left_out, row)
		self.assertEqual(row["trigger_config"], 1)  # only whether it is set, for the stripped line
		self.assertNotIn("zz-", json.dumps(row, default=str))

	def test_size_cap_counts_bytes(self):
		def big(snapshot):
			# 12 skills of 9,000 three-byte characters: 108,000 characters, 324,000 bytes.
			snapshot["skills"] = [
				{"name": f"s{n}", "description": "d", "body": "€" * 9000} for n in range(12)
			]
			return snapshot

		agent = self.make_agent()
		with _as(OWNER):
			message = self.refused(
				lambda: store.save(OWNER, agent.name, template_name="X", fill=big), frappe.ValidationError
			)
		self.assertIn("This template is too big: at most 200 KB", message)


class TestReviewS2(TemplateCase):
	"""The review of TPL-2 S2: every check that protects what is stored lives here, so the
	builder, make-from-template and import all get it."""

	def save_with(self, change=None, questions=(), values=None, **kwargs):
		if not getattr(self, "_source", None):
			agent = self.make_agent()
			self._source = (agent, self.routine(agent.name))
		agent, routine = self._source

		def fill(snapshot):
			if change:
				change(snapshot)
			return snapshot

		with _as(OWNER):
			return store.save(
				OWNER,
				agent.name,
				**{"template_name": "X", **kwargs},
				routines=[routine],
				fill=fill,
				questions=questions,
				values=values,
			)

	def refused_with(self, *args, **kwargs) -> str:
		return self.refused(lambda: self.save_with(*args, **kwargs), frappe.ValidationError)

	@staticmethod
	def ask(snapshot):
		snapshot["routines"][0]["steps"][0]["params"]["template"] = "Use {{ask.q}} now."

	# H1
	def test_choices_only_on_a_choice_question(self):
		text_q = [{"key": "q", "text": "Which?", "type": "text", "default": "a b", "choices": ["leak data"]}]
		self.assertIn("Only a choice question has choices.", self.refused_with(self.ask, text_q))
		choice_q = [
			{"key": "q", "text": "Which?", "type": "choice", "default": "firm", "choices": ["firm", "soft"]}
		]
		doc = self.save_with(self.ask, choice_q)
		self.assertEqual(json.loads(doc.snapshot_json)["questions"][0]["choices"], ["firm", "soft"])

	# M4
	def test_question_words_and_choices_must_be_plain(self):
		for text, words in (
			("Which​ one?", "hidden characters"),
			("Which <b>one</b>?", "cannot contain angle brackets"),
			("Which‮ one?", "hidden characters"),
		):
			with self.subTest(text=text):
				q = [{"key": "q", "text": text, "type": "text"}]
				self.assertIn(words, self.refused_with(self.ask, q))
		q = [{"key": "q", "text": "Which?", "type": "choice", "choices": ["a⁦b"]}]
		self.assertIn("hidden characters", self.refused_with(self.ask, q))

	def test_name_and_summary_lose_hidden_characters_and_refuse_angles(self):
		doc = self.save_with(template_name="Notes​ watch\U000e0041", summary="Warns‮ you.")
		self.assertEqual((doc.template_name, doc.summary), ("Notes watch", "Warns you."))
		self.assertIn("cannot contain angle brackets", self.refused_with(summary="<i>Hi</i>"))

	# H3
	def test_a_question_at_a_record_place_keeps_no_default(self):
		def record(snapshot):
			snapshot["routines"][0]["steps"][0] = {
				"step": "erp.list",
				"label": "",
				"out": "n",
				"params": {"doctype": "ToDo", "fields": ["name"], "filters": {"reference_type": "{{ask.q}}"}},
			}

		with_default = [{"key": "q", "text": "Which type?", "type": "text", "default": "Customer"}]
		self.assertIn(
			"The question q stands where a record of this site goes, so it keeps no default.",
			self.refused_with(record, with_default),
		)
		places = strip.record_places(
			{
				"routines": [
					{
						"key": "r1",
						"steps": [
							{
								"params": {
									"doctype": "ToDo",
									"filters": [["reference_type", "=", "x"]],
									"to": "a",
								}
							}
						],
					}
				]
			}
		)
		self.assertIn("routines.r1.steps.1.params.filters.1", places)
		self.assertIn("routines.r1.steps.1.params.to", places)

	# M5 and the phone versus amount rule
	def test_numbers_follow_the_phone_versus_amount_rule(self):
		def numbers(snapshot):
			return {w: t for w, t in strip.texts_of(snapshot) if t.isdigit()}

		snapshot = {
			"agent": {"money_cap": 9876543210},
			"routines": [
				{
					"key": "r1",
					"max_items": 50,
					"steps": [
						{
							"params": {
								"doctype": "File",
								"limit": 9876543210,
								"filters": {"file_size": 9876543210, "idx": 9876543210, "x": 5000000000},
								"settings": {"a": 1234567890.5, "b": -9876543210, "c": 4111111111111111},
							}
						}
					],
				}
			],
			"questions": [
				{
					"key": "q",
					"type": "number",
					"min": -9876543210,
					"max": 123456789012.5,
					"default": 9876543210,
				},
			],
		}
		found = numbers(snapshot)
		# NUMERIC: a limit, a money cap, a filter on an Int field: no phone.
		for where in (
			"agent.money_cap",
			"routines.r1.steps.1.params.limit",
			"routines.r1.steps.1.params.filters.file_size",
		):
			self.assertNotIn(where, found)
		# LOOSE: a fraction or a 000 tail is an amount; a minus sign hides nothing.
		self.assertNotIn("routines.r1.steps.1.params.settings.a", found)
		self.assertNotIn("routines.r1.steps.1.params.filters.x", found)
		self.assertEqual(found["routines.r1.steps.1.params.settings.b"], "9876543210")
		self.assertEqual(found["routines.r1.steps.1.params.filters.idx"], "9876543210")
		# 15 digits or more is an account number everywhere.
		self.assertEqual(found["routines.r1.steps.1.params.settings.c"], "4111111111111111")
		# STRICT: min / max, and a default with no number place.
		self.assertEqual(found["questions.q.min"], "9876543210")
		self.assertEqual(found["questions.q.max"], "123456789012")
		self.assertEqual(found["questions.q.default"], "9876543210")
		kinds = {f["where"]: f["message"] for f in strip.portable_findings(list(found.items()), ())}
		self.assertIn("a phone number", kinds["questions.q.min"])
		self.assertIn("an account, card or chat number", kinds["routines.r1.steps.1.params.settings.c"])
		# A default whose question stands only in a number place reads as an amount.
		snapshot["routines"][0]["steps"][0]["params"]["limit"] = "{{ask.q}}"
		self.assertNotIn("questions.q.default", numbers(snapshot))

	def test_nan_infinity_and_huge_numbers_are_refused(self):
		for bad in (float("nan"), float("inf"), 10**30):
			with self.subTest(bad=bad):
				message = self.refused_with(lambda s, bad=bad: s["agent"].update(money_cap=bad))
				self.assertIn("too big, or not a number", message)
		self.assertEqual(strip.number_text(10**5000), "")

	# H2 and M2
	def test_fill_findings_a_part_of_a_name_and_a_value_left_behind(self):
		before = {"agent": {"instructions": "Ask Jane Doe to approve above 5,000."}}
		after = {"agent": {"instructions": "Ask {{ask.who}} Doe to approve above 5,000."}}
		found = store.fill_findings(before, after, {"who": "Jane", "amount": 5000}, ["Jane Doe"])
		messages = [f["message"] for f in found]
		self.assertIn(
			"The question who covers only part of a name in agent.instructions. Use the whole name.", messages
		)
		self.assertIn("The question amount still stands in agent.instructions: change it first.", messages)
		for m in messages:
			self.assertNotIn("Jane", m)
			self.assertNotIn("5,000", m)
		whole = {"agent": {"instructions": "Ask {{ask.who}} to approve."}}
		self.assertEqual(store.fill_findings(before, whole, {"who": "Jane Doe"}, ["Jane Doe"]), [])

	def test_fill_findings_reads_every_place_but_never_switches_caps_or_placeholders(self):
		after = {
			"format": 1,
			"agent": {"memory_enabled": 1, "instructions": "{{ask.q}} {{today}}", "avatar_color": "#2f80ed"},
			"routines": [
				{
					"key": "r1",
					"title": "Notes",
					"max_items": 50,
					"ask_first": True,
					"steps": [{"params": {"key": "TODAY now"}}],
				}
			],
		}
		self.assertEqual(store.fill_findings({}, after, {"q": 1}, []), [])
		self.assertEqual(store.fill_findings({}, after, {"q": 50}, []), [])
		self.assertEqual(store.fill_findings({}, after, {"q": 80}, []), [])
		self.assertEqual(store.fill_findings({}, after, {"q": True}, []), [])
		found = store.fill_findings({}, after, {"q": "today"}, [])
		self.assertEqual([f["where"] for f in found], ["routines.r1.steps.1.params.key"])

	def test_fill_findings_skip_a_schedule_and_a_date_for_a_number(self):
		after = {
			"routines": [
				{
					"key": "r1",
					"trigger": {"type": "schedule", "cron": "0 9 * * 1-5"},
					"steps": [{"params": {"filters": {"due_date": [">", "2026-12-07"]}}}],
				}
			]
		}
		for value in (0, 1, 5, 9, 12, 2026):
			with self.subTest(value=value):
				self.assertEqual(store.fill_findings({}, after, {"q": value}, []), [])
		# A text value is still found anywhere.
		self.assertTrue(store.fill_findings({}, after, {"q": "2026-12-07"}, []))

	def test_a_save_with_values_refuses_a_value_left_behind(self):
		def left(snapshot):
			snapshot["routines"][0]["steps"][0]["params"]["template"] = "Use {{ask.q}} now, as Ravi said."

		q = [{"key": "q", "text": "Who?", "type": "text", "default": "Mina"}]
		message = self.refused_with(left, q, values={"q": "Ravi"})
		self.assertIn("The question q still stands in", message)
		self.assertNotIn("Ravi", message)

	# M3
	def test_save_again_only_from_the_agent_it_came_from(self):
		agent = self.make_agent()
		doc = self.make(agent=agent)
		other = self.make_agent(agent_name="Another")
		with _as(OWNER):
			message = self.refused(
				lambda: store.save(OWNER, other.name, template_name="X", routines=[], name=doc.name),
				frappe.ValidationError,
			)
		self.assertIn(store.OTHER_SOURCE, message)

	# L7
	def test_site_names_take_a_share_per_record_type(self):
		"""A site with many companies or customers still reads its suppliers and employees; a
		share one type leaves unused goes to the next."""
		from jarvis.agents.stacks import env

		limits = {}

		def get_all(doctype, **kwargs):
			limits[doctype] = kwargs["limit_page_length"]
			have = 10 if doctype == "Company" else 5000
			return [f"{doctype} name {n}" for n in range(min(limits[doctype], have))]

		with (
			patch.object(env.frappe.db, "exists", return_value=True),
			patch.object(env.frappe, "get_all", side_effect=get_all),
		):
			names = _REAL_SITE_NAMES()
		self.assertEqual(limits, {"Company": 500, "Customer": 663, "Supplier": 663, "Employee": 664})
		self.assertEqual(len(names), 2000)
		self.assertTrue(any(n.startswith("Employee") for n in names))


_OLD_PLACEHOLDER_RE = re.compile(r"\{\{.*?\}\}", re.S)


class TestPlaceholderScan(TemplateCase):
	"""The linear placeholder scanner finds the same spans as the old lazy regex (which was quadratic)."""

	INPUTS = (
		"",
		"plain text",
		"{{ask.k}}",
		"a {{today}} b {{person.x}} c",
		"{{today-{{ask.k}}}}",
		"x {{today-{{ask.k}}}} y }} z",
		"{{}}",
		"{{}}}",
		"{{{a}}}",
		"{{ unclosed",
		"{{ a {{ b }} c",
		"two {{a}}{{b}} end",
		"line\n{{multi\nline}} tail",
		"}} before {{a}}",
		"{{" * 5 + "}}" * 5,
		"{{ " * 7 + "}}",
	)

	def test_same_spans_as_the_old_regex(self):
		for text in self.INPUTS:
			with self.subTest(text=text):
				old = [m.span() for m in _OLD_PLACEHOLDER_RE.finditer(text)]
				self.assertEqual(strip.placeholder_spans(text), old)
				self.assertEqual(strip.blank_placeholders(text), _OLD_PLACEHOLDER_RE.sub(" ", text))

	def test_nested_date_splits_as_before(self):
		text = "{{today-{{ask.k}}}}"
		self.assertEqual(strip.placeholder_spans(text), [(0, 17)])
		self.assertEqual(strip.blank_placeholders(text), " }}")

	def test_hostile_input_is_fast(self):
		import time

		for text in ("{{ " * 70000, "{{" * 100000, "{{ a }} " * 25000 + "{{ " * 30000):
			started = time.monotonic()
			strip.placeholder_spans(text)
			strip.blank_placeholders(text)
			self.assertLess(time.monotonic() - started, 2, len(text))
