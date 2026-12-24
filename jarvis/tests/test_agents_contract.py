"""The frozen agents framework contract: tables, fields, endpoints and row access.

Four build lanes code against these names at once, so a rename or a lost field
fails here before it reaches a lane. The row-access test proves the agent's own
generic read tools (``get_list``, ``query``) cannot reach another person's
memory, routines, runs, run steps or channel links.
"""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.exceptions import JarvisError, PermissionDeniedError
from jarvis.tests._user_agent_helpers import ONE_STEP
from jarvis.tests.test_part3_security import _as, _ensure_user
from jarvis.tools.get_list import get_list
from jarvis.tools.query import query

REFUSAL = (frappe.ValidationError, frappe.PermissionError)
USER_A = "afc-usera@example.com"
USER_B = "afc-userb@example.com"
ADMIN_B = "afc-adminb@example.com"  # System Manager, still not user A

FIELDS = {
	"Jarvis User Agent": (
		"avatar_shape",
		"avatar_color",
		"model_ref",
		"visibility",
		"access",
		"connector_actions",
		"memory_enabled",
		"own_skills",
		"telegram_enabled",
		"telegram_bot_token",
		"telegram_bot_username",
		"ability_level",
		"computer",
		"computer_ask_first",
		"computer_sites_mode",
		"web_enabled",
		"template_id",
		"template_version",
	),
	"Jarvis User Agent Access": ("principal_type", "principal"),
	"Jarvis Agent Template": (
		"template_name",
		"template_id",
		"summary",
		"origin",
		"visibility",
		"access",
		"version",
		"framework_version",
		"source_agent",
		"snapshot_json",
		"stripped_json",
		"lint_json",
		"made_count",
		"checksum",
	),
	"Jarvis Agent Template Access": ("principal_type", "principal"),
	"Jarvis User Agent Connector Action": ("connector", "action"),
	"Jarvis Agent Memory": ("agent", "user", "content", "version"),
	"Jarvis Routine": (
		"agent",
		"routine_owner",
		"title",
		"enabled",
		"version",
		"trigger_type",
		"cron",
		"timezone",
		"skip_holidays",
		"holiday_list",
		"event_doctype",
		"event",
		"event_condition",
		"max_items",
		"max_model_calls",
		"golden_json",
		"steps",
		"next_run_at",
	),
	"Jarvis Routine Step": ("step_no", "step", "params_json", "out", "label"),
	"Jarvis Routine Run": (
		"routine",
		"routine_version",
		"run_user",
		"trigger",
		"status",
		"current_step",
		"dedupe_key",
		"state_json",
		"approval_request",
		"exceptions_json",
		"model_calls",
		"error",
		"started_at",
		"finished_at",
	),
	"Jarvis Routine Run Step": (
		"run",
		"step_no",
		"step",
		"status",
		"input_json",
		"output_json",
		"model_used",
		"run_as",
		"duration_ms",
	),
	"Jarvis Channel Link": ("channel", "account", "sender_id", "user", "status", "linked_at"),
	"Jarvis Channel Link Code": ("code_hash", "user", "agent", "expires_at", "used_at"),
	"Jarvis Computer Session": (
		"agent",
		"agent_id",
		"person",
		"lease",
		"state",
		"control",
		"live_key",
		"started_at",
		"last_used_at",
	),
	"Jarvis Computer Action": ("session", "agent", "person", "action", "target", "duration_ms", "ok"),
	"Jarvis Web Action": ("agent", "person", "kind", "target", "allowed", "reason"),
	"Jarvis Site Login": ("person", "host", "username", "secret", "label", "last_used"),
	"Jarvis Site Login Agent": ("login", "person", "host", "agent", "no_ask", "no_ask_at"),
	"Jarvis Site Login Limit": ("person", "host", "attempts", "failed_at", "used_cards"),
	"Jarvis Approval Request": ("routine_run",),
}

ENDPOINTS = {
	"api_agents": (
		"list_agents",
		"get_agent",
		"create_agent",
		"update_agent",
		"delete_agent",
		"go_live",
		"mark_test",
		"mark_chat_answer",
		"correct_chat_answer",
		"set_access",
		"list_models",
		"list_connector_actions_for_pick",
		"list_skills_for_pick",
		"list_my_apps",
		"list_teammates",
	),
	"api_memory": ("get_my_memory", "set_my_memory", "clear_my_memory"),
	"api_settings": ("get_agent_settings", "set_agent_settings"),
	"api_routines": (
		"list_routines",
		"get_routine",
		"copy_routine",
		"set_routine_enabled",
		"set_routine_apps_by_itself_off",
		"delete_routine",
		"run_routine_now",
		"try_routine",
		"mark_try",
		"get_try_detail",
		"list_runs",
		"get_run",
		"list_steps",
		"retry_run",
		"submit_run_drafts",
		"list_agent_runs",
		"get_routine_start",
		"set_routine_start",
		"get_start_fields",
		"get_start_apps",
		"check_routine_watch",
		"make_routine_secret",
	),
	"api_routine_editor": (
		"create_routine",
		"get_routine_editor",
		"save_routine_steps",
		"get_step_lists",
		"get_record_fields",
		"search_reports",
		"get_report_settings",
		"get_report_columns",
		"get_routine_proposal",
		"get_proposal_record_fields",
		"save_routine_proposal",
	),
	"api_run_view": ("list_run_view", "get_run_view"),
	"api_routine_suggest": ("get_repeat_offer", "start_repeat_offer", "decline_repeat_offer"),
	"api_channels": ("start_channel_link", "unlink_channel"),
	"api_computer": (
		"get_computer",
		"take_control",
		"hand_back",
		"close_computer",
		"watch",
		"get_preview",
		"list_computer_activity",
		"list_site_logins",
		"save_site_login",
		"delete_site_login",
		"allow_site_login",
		"ask_before_sign_in",
		"confirm_site_login",
		"signed_in_by_hand",
		"confirm_pay",
	),
	"api_web": ("list_web_activity",),
	"site_templates.api": (
		"list_templates",
		"get_template",
		"set_template_access",
		"delete_template",
		"rename_template",
		"remove_template",
		"restore_shipped_template",
		"export_template",
	),
}

# (doctype, the field that names the person a row belongs to)
PRIVATE = (
	("Jarvis Agent Memory", "user"),
	("Jarvis Routine", "routine_owner"),
	("Jarvis Routine Run", "run_user"),
	("Jarvis Routine Run Step", "run_as"),
	("Jarvis Channel Link", "user"),
	("Jarvis Channel Link Code", "user"),
	("Jarvis Computer Session", "person"),
	("Jarvis Computer Action", "person"),
	("Jarvis Web Action", "person"),
	("Jarvis Site Login", "person"),
	("Jarvis Site Login Agent", "person"),
	("Jarvis Site Login Limit", "person"),
)

UNIQUE_INDEXES = (
	("Jarvis Agent Memory", ("agent", "user")),
	("Jarvis Channel Link", ("channel", "account", "sender_id")),
	("Jarvis Site Login", ("person", "host", "username")),
	("Jarvis Site Login Agent", ("login", "agent")),
)


def _set_owner(doctype: str, name: str, owner: str) -> None:
	# db_insert stamps the session user as owner; the server writers set it after.
	frappe.db.set_value(doctype, name, "owner", owner, update_modified=False)


def _seed_for_user_a() -> dict[str, str]:
	"""One row of each private doctype that belongs to user A, written as the
	server writes them (no controller, no permission check)."""
	agent = f"afc-agent-{frappe.generate_hash(length=8)}"
	run = f"afc-run-{frappe.generate_hash(length=8)}"
	routine = f"afc-routine-{frappe.generate_hash(length=8)}"
	values = {
		"Jarvis Agent Memory": {"agent": agent, "user": USER_A, "content": "a fact"},
		"Jarvis Routine": {"agent": agent, "routine_owner": USER_A, "title": "A's routine"},
		"Jarvis Routine Run": {"routine": routine, "run_user": USER_A, "status": "completed"},
		"Jarvis Routine Run Step": {"run": run, "step_no": 1, "step": "list_docs", "run_as": USER_A},
		"Jarvis Channel Link": {
			"channel": "telegram",
			"account": agent,
			"sender_id": frappe.generate_hash(length=8),
			"user": USER_A,
			"status": "active",
		},
		"Jarvis Channel Link Code": {"code_hash": frappe.generate_hash(length=32), "user": USER_A},
		"Jarvis Computer Session": {"agent": agent, "person": USER_A, "state": "ready"},
		"Jarvis Computer Action": {"agent": agent, "person": USER_A, "action": "open"},
		"Jarvis Web Action": {"agent": agent, "person": USER_A, "kind": "search", "allowed": 1},
		"Jarvis Site Login": {
			"person": USER_A,
			"host": "example.com",
			"username": f"a-{frappe.generate_hash(length=8)}",
			"secret": "********",
		},
		"Jarvis Site Login Agent": {
			"login": f"afc-login-{frappe.generate_hash(length=8)}",
			"person": USER_A,
			"host": "example.com",
			"agent": agent,
		},
		"Jarvis Site Login Limit": {"person": USER_A, "host": "example.com", "attempts": "[]"},
	}
	names = {}
	for doctype, fields in values.items():
		doc = frappe.new_doc(doctype)
		doc.update(fields)
		doc.name = run if doctype == "Jarvis Routine Run" else frappe.generate_hash(length=10)
		doc.db_insert()
		_set_owner(doctype, doc.name, USER_A)
		names[doctype] = doc.name
	return names


def _seed_agent(owner: str) -> str:
	"""A user agent row owned by ``owner``, written without its controller."""
	doc = frappe.new_doc("Jarvis User Agent")
	doc.update(
		{
			"agent_name": "afc agent",
			"instructions": "help",
			"agent_id": f"agent-u-{frappe.generate_hash(length=10)}",
		}
	)
	doc.name = frappe.generate_hash(length=10)
	doc.db_insert()
	_set_owner("Jarvis User Agent", doc.name, owner)
	return doc.name


def _routine(agent: str, **over) -> dict:
	values = {"doctype": "Jarvis Routine", "agent": agent, "title": "afc routine", "enabled": 1}
	values.update(over)
	return values


def _refused(write) -> bool:
	"""True when ``write`` raised: a refusal of any kind (role, row, validation)."""
	try:
		write()
	except (frappe.ValidationError, frappe.PermissionError, JarvisError):
		return True
	return False


def _routines_of(owner: str) -> list[str]:
	return frappe.get_all("Jarvis Routine", filters={"routine_owner": owner}, pluck="name")  # test read


def _visible(read) -> list[str]:
	"""Names a generic read tool returns, or none when it refuses the doctype."""
	try:
		result = read()
	except (PermissionDeniedError, frappe.PermissionError):
		return []
	rows = result.get("rows") if isinstance(result, dict) else result
	return [r["name"] for r in rows or []]


def _kept_fields() -> tuple:
	import inspect

	from jarvis.jarvis.doctype.jarvis_user_agent.jarvis_user_agent import JarvisUserAgent

	return tuple(
		f
		for f in FIELDS["Jarvis User Agent"]
		if f'"{f}"' in inspect.getsource(JarvisUserAgent._keep_server_fields)
	)


class TestAgentsContract(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		_ensure_user(USER_A, ["Jarvis User"])
		_ensure_user(USER_B, ["Jarvis User"])
		_ensure_user(ADMIN_B, ["Jarvis User"])
		frappe.get_doc("User", ADMIN_B).add_roles("System Manager")

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_doctypes_and_fields_exist(self):
		for doctype, fields in FIELDS.items():
			meta = frappe.get_meta(doctype)
			for field in fields:
				with self.subTest(doctype=doctype, field=field):
					self.assertTrue(meta.has_field(field), f"{doctype}.{field} is missing")
		self.assertIn(
			"Routine", frappe.get_meta("Jarvis Approval Request").get_field("source").options.split("\n")
		)
		self.assertEqual(
			frappe.get_meta("Jarvis Approval Request").get_field("routine_run").options, "Jarvis Routine Run"
		)

	def test_composite_unique_indexes_exist(self):
		for doctype, columns in UNIQUE_INDEXES:
			with self.subTest(doctype=doctype):
				rows = frappe.db.sql(f"SHOW INDEX FROM `tab{doctype}` WHERE Non_unique = 0", as_dict=True)
				keys: dict[str, list[str]] = {}
				for row in sorted(rows, key=lambda r: r.Seq_in_index):
					keys.setdefault(row.Key_name, []).append(row.Column_name)
				self.assertIn(list(columns), list(keys.values()))

	def test_api_endpoints_whitelisted(self):
		for module, names in ENDPOINTS.items():
			for name in names:
				with self.subTest(endpoint=f"{module}.{name}"):
					fn = frappe.get_attr(f"jarvis.agents.{module}.{name}")
					self.assertIn(fn, frappe.whitelisted)
					self.assertTrue(getattr(fn, "__jarvis_gated__", False), "missing @require_jarvis_user")

	def test_list_steps_answers_the_registry(self):
		from jarvis.agents.api_routines import list_steps
		from jarvis.agents.step_registry import STEPS

		with _as(USER_A):
			out = list_steps()
		self.assertTrue(out["ok"])
		self.assertEqual([row["step"] for row in out["data"]], list(STEPS))
		for row in out["data"]:
			self.assertEqual(set(row), {"step", "label", "kind", "params_schema"})

	def test_generic_tools_cannot_read_new_doctypes(self):
		seeded = _seed_for_user_a()
		for doctype, _field in PRIVATE:
			self.assertTrue(frappe.db.exists(doctype, seeded[doctype]), f"{doctype} seed missing")
		with _as(USER_A):
			# Control: the owner reaches their own routine, so the check below can fail.
			self.assertIn(
				seeded["Jarvis Routine"],
				_visible(lambda: get_list("Jarvis Routine", fields=["name"], limit=100)),
			)
		for user in (USER_B, ADMIN_B):
			with _as(user):
				for doctype, _field in PRIVATE:
					with self.subTest(user=user, doctype=doctype):
						by_list = _visible(lambda dt=doctype: get_list(dt, fields=["name"], limit=100))
						by_query = _visible(
							lambda dt=doctype: query({"from": dt, "select": ["name"], "limit": 100})
						)
						self.assertNotIn(seeded[doctype], by_list)
						self.assertNotIn(seeded[doctype], by_query)

	def test_a_jarvis_user_cannot_write_routines_by_any_generic_door(self):
		from frappe.client import insert as client_insert

		from jarvis.tools.create_doc import create_doc
		from jarvis.tools.update_doc import update_doc

		agent_a = _seed_agent(USER_A)
		agent_b = _seed_agent(USER_B)
		owned = frappe.get_doc(_routine(agent_a, enabled=0))
		owned.flags.from_agents_api = True
		owned.routine_owner = USER_A
		owned.insert(ignore_permissions=True)
		before_a = _routines_of(USER_A)
		with _as(USER_B):
			for name, write in {
				"orm insert": lambda: frappe.get_doc(_routine(agent_a, routine_owner=USER_A)).insert(),
				"orm insert own agent": lambda: frappe.get_doc(_routine(agent_b)).insert(),
				"frappe.client.insert": lambda: client_insert(_routine(agent_a, routine_owner=USER_A)),
				"create_doc tool": lambda: create_doc(
					"Jarvis Routine", {"agent": agent_a, "title": "x", "routine_owner": USER_A, "enabled": 1}
				),
				"update_doc tool": lambda: update_doc(
					"Jarvis Routine", owned.name, {"routine_owner": USER_B, "enabled": 1}
				),
			}.items():
				with self.subTest(door=name):
					self.assertTrue(_refused(write), f"{name} was not refused")
		self.assertEqual(_routines_of(USER_A), before_a)
		self.assertEqual(_routines_of(USER_B), [])
		self.assertEqual(frappe.db.get_value("Jarvis Routine", owned.name, "enabled"), 0)

	def test_routine_insert_forces_the_caller_as_owner_and_off(self):
		agent_b = _seed_agent(USER_B)
		agent_a = _seed_agent(USER_A)
		with _as(USER_B):
			# A path that skips the role check but not the controller (no API flag).
			doc = frappe.get_doc(_routine(agent_b, routine_owner=USER_A, version=7, next_run_at="2030-01-01"))
			doc.insert(ignore_permissions=True)
			self.assertEqual(
				(doc.routine_owner, doc.enabled, doc.version, doc.next_run_at), (USER_B, 0, 1, None)
			)
			with self.assertRaises(frappe.PermissionError):
				frappe.get_doc(_routine(agent_a)).insert(ignore_permissions=True)
			doc.routine_owner = USER_A
			with self.assertRaises(frappe.PermissionError):
				doc.save(ignore_permissions=True)
		frappe.local.jarvis_dispatch_depth = 1
		try:
			with self.assertRaises(frappe.PermissionError):
				frappe.get_doc(_routine(agent_b)).insert(ignore_permissions=True)
		finally:
			frappe.local.jarvis_dispatch_depth = 0

	def test_routine_limits_trigger_and_steps_are_checked(self):
		agent_b = _seed_agent(USER_B)
		with _as(USER_B):
			doc = frappe.get_doc(_routine(agent_b, max_items=500, max_model_calls=-3))
			doc.insert(ignore_permissions=True)
			self.assertEqual((doc.max_items, doc.max_model_calls), (50, 1))
			for name, over in {
				"bad cron": {"trigger_type": "schedule", "cron": "every day"},
				"holidays without a list": {
					"trigger_type": "schedule",
					"cron": "0 9 * * *",
					"skip_holidays": 1,
				},
				"event without a doctype": {"trigger_type": "document_event", "event": "on_submit"},
				"event without an event": {"trigger_type": "document_event", "event_doctype": "ToDo"},
				"condition not an object": {"event_condition": "[1, 2]"},
				"condition not json": {"event_condition": "doc.status == 'Open'"},
				"empty step": {"steps": [{"step_no": 1, "step": "  "}]},
			}.items():
				with self.subTest(name):
					with self.assertRaises(frappe.ValidationError):
						frappe.get_doc(_routine(agent_b, **over)).insert(ignore_permissions=True)

	@patch(
		"jarvis.agents.card.models_offered",
		return_value=[{"ref": "openrouter/anthropic/claude-sonnet-4.5", "label": "x", "is_default": True}],
	)
	def test_agent_card_fields_are_checked(self, _pool):
		def card(**over):
			doc = frappe.new_doc("Jarvis User Agent")
			doc.update({"agent_name": "afc", "instructions": "help"})
			doc.update(over)
			return doc

		good = card(
			avatar_color="#2f80ed",
			model_ref="openrouter/anthropic/claude-sonnet-4.5",
			own_skills=[{"skill_name": "GST Check_1", "description": "Check a return.", "body": "Do it."}],
			visibility="Shared",
			access=[
				{"principal_type": "User", "principal": USER_B},
				{"principal_type": "Role", "principal": "Jarvis User"},
			],
		)
		good._validate_card()
		self.assertEqual((good.avatar_shape, good.own_skills[0].skill_name), ("circle", "gst-check-1"))
		bad = {
			"avatar shape": {"avatar_shape": "triangle"},
			"avatar color": {"avatar_color": "blue"},
			"model without provider": {"model_ref": "gpt-5.1"},
			"model dot dot segment": {"model_ref": "openrouter/../x"},
			"model empty segment": {"model_ref": "openrouter//x"},
			"skill without a name": {"own_skills": [{"skill_name": "!!", "description": "d", "body": "b"}]},
			"skill name too long": {
				"own_skills": [{"skill_name": "a" * 61, "description": "d", "body": "b"}]
			},
			"skill without a description": {
				"own_skills": [{"skill_name": "a", "description": " ", "body": "b"}]
			},
			"skill description too long": {
				"own_skills": [{"skill_name": "a", "description": "d" * 301, "body": "b"}]
			},
			"skill without a body": {"own_skills": [{"skill_name": "a", "description": "d", "body": " "}]},
			"skill body too long": {
				"own_skills": [{"skill_name": "a", "description": "d", "body": "b" * 20001}]
			},
			"two skills with one name": {
				"own_skills": [
					{"skill_name": "a b", "description": "d", "body": "b"},
					{"skill_name": "A_B", "description": "d", "body": "b"},
				]
			},
			"21 skills": {
				"own_skills": [{"skill_name": f"s{n}", "description": "d", "body": "b"} for n in range(21)]
			},
			"share with Guest": {"access": [{"principal_type": "User", "principal": "Guest"}]},
			"share with All": {"access": [{"principal_type": "Role", "principal": "All"}]},
			"share with Administrator": {
				"access": [{"principal_type": "User", "principal": "Administrator"}]
			},
			"share with nobody real": {
				"access": [{"principal_type": "User", "principal": "nobody@afc.example"}]
			},
			"shared with a shell": {"visibility": "Shared", "allow_shell": 1},
			"shared with a browser": {"visibility": "Shared", "allow_browser": 1},
			"connector that does not exist": {
				"connector_actions": [{"connector": "afc-none", "action": "send"}]
			},
		}
		for name, over in bad.items():
			with self.subTest(name):
				with self.assertRaises(REFUSAL):
					card(**over)._validate_card()
		frappe.db.set_value("User", USER_B, "enabled", 0)
		try:
			with self.assertRaises(REFUSAL):
				card(access=[{"principal_type": "User", "principal": USER_B}])._validate_card()
		finally:
			frappe.db.set_value("User", USER_B, "enabled", 1)

	def test_telegram_bot_username_is_kept_server_side(self):
		self.assertIn("telegram_bot_username", _kept_fields())

	def test_a_system_manager_cannot_read_another_persons_rows(self):
		seeded = _seed_for_user_a()
		for user in (USER_B, ADMIN_B):
			for doctype, name in seeded.items():
				for ptype in ("read", "write", "delete"):
					with self.subTest(user=user, doctype=doctype, ptype=ptype):
						self.assertFalse(frappe.has_permission(doctype, ptype, doc=name, user=user))
				with self.subTest(user=user, doctype=doctype, door="get_doc"), _as(user):
					with self.assertRaises(frappe.PermissionError):
						frappe.get_doc(doctype, name).check_permission("read")
		# The hook only narrows: the role row still decides who may read at all.
		for doctype, name in seeded.items():
			hook = frappe.get_hooks("has_permission")[doctype][0]
			doc = frappe.get_doc(doctype, name)  # to hand the hook the row
			with self.subTest(doctype=doctype, who="owner"):
				self.assertTrue(frappe.get_attr(hook)(doc, "read", USER_A))
				# A computer row is server state (Amendments 17): its person may only read it.
				may_write = doctype not in (
					"Jarvis Computer Session",
					"Jarvis Computer Action",
					"Jarvis Web Action",
					"Jarvis Site Login",
					"Jarvis Site Login Agent",
					"Jarvis Site Login Limit",
				)
				self.assertEqual(frappe.get_attr(hook)(doc, "write", USER_A), may_write)
				self.assertTrue(frappe.has_permission(doctype, "read", doc=name, user="Administrator"))

	def test_routine_store_is_the_write_path(self):
		from jarvis.agents import routine_store

		agent_a = _seed_agent(USER_A)
		name = routine_store.save_routine(
			{"agent": agent_a, "title": "stored", "enabled": 1, "steps": [dict(ONE_STEP)]}, owner=USER_A
		)
		self.assertEqual(
			frappe.db.get_value("Jarvis Routine", name, ["routine_owner", "owner", "enabled"]),
			(USER_A, USER_A, 0),
		)
		routine_store.save_routine({"title": "renamed"}, owner=USER_A, name=name)
		self.assertEqual(frappe.db.get_value("Jarvis Routine", name, "title"), "renamed")
		with self.assertRaises(frappe.PermissionError):
			routine_store.save_routine({"title": "mine now"}, owner=USER_B, name=name)
		with self.assertRaises(frappe.PermissionError):
			routine_store.set_enabled(name, True, owner=USER_B)
		with self.assertRaises(frappe.PermissionError):
			routine_store.delete_routine(name, owner=USER_B)
		routine_store.set_enabled(name, True, owner=USER_A)
		self.assertEqual(frappe.db.get_value("Jarvis Routine", name, "enabled"), 1)
		routine_store.set_enabled(name, False, owner=USER_A)
		self.assertEqual(frappe.db.get_value("Jarvis Routine", name, "enabled"), 0)
		# A direct save by the owner (a Jarvis User, read-only role) cannot switch it on.
		with _as(USER_A):
			doc = frappe.get_doc("Jarvis Routine", name)
			doc.enabled = 1
			with self.assertRaises(frappe.PermissionError):
				doc.save()
		self.assertEqual(frappe.db.get_value("Jarvis Routine", name, "enabled"), 0)
		routine_store.delete_routine(name, owner=USER_A)
		self.assertFalse(frappe.db.exists("Jarvis Routine", name))
