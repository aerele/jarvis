"""The frozen agents framework contract: tables, fields, endpoints and row access.

Four build lanes code against these names at once, so a rename or a lost field
fails here before it reaches a lane. The row-access test proves the agent's own
generic read tools (``get_list``, ``query``) cannot reach another person's
memory, routines, runs, run steps or channel links.
"""

from __future__ import annotations

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.exceptions import PermissionDeniedError
from jarvis.tests.test_part3_security import _as, _ensure_user
from jarvis.tools.get_list import get_list
from jarvis.tools.query import query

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
		"skills_json",
		"telegram_enabled",
		"telegram_bot_token",
		"telegram_bot_username",
	),
	"Jarvis User Agent Access": ("principal_type", "principal"),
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
	"Jarvis Approval Request": ("routine_run",),
}

ENDPOINTS = {
	"api_agents": (
		"list_agents",
		"get_agent",
		"create_agent",
		"update_agent",
		"delete_agent",
		"set_access",
		"list_models",
		"list_connector_actions_for_pick",
		"list_skills_for_pick",
	),
	"api_memory": ("get_my_memory", "set_my_memory", "clear_my_memory"),
	"api_routines": (
		"list_routines",
		"get_routine",
		"copy_routine",
		"set_routine_enabled",
		"delete_routine",
		"run_routine_now",
		"list_runs",
		"get_run",
		"list_steps",
		"retry_run",
		"list_agent_runs",
	),
	"api_channels": ("start_channel_link", "unlink_channel"),
}

# (doctype, the field that names the person a row belongs to)
PRIVATE = (
	("Jarvis Agent Memory", "user"),
	("Jarvis Routine", "routine_owner"),
	("Jarvis Routine Run", "run_user"),
	("Jarvis Routine Run Step", "run_as"),
	("Jarvis Channel Link", "user"),
	("Jarvis Channel Link Code", "user"),
)

UNIQUE_INDEXES = (
	("Jarvis Agent Memory", ("agent", "user")),
	("Jarvis Channel Link", ("channel", "account", "sender_id")),
)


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
	}
	names = {}
	for doctype, fields in values.items():
		doc = frappe.new_doc(doctype)
		doc.update(fields)
		doc.owner = USER_A
		doc.name = frappe.generate_hash(length=10)
		doc.db_insert()
		names[doctype] = doc.name
	return names


def _visible(read) -> list[str]:
	"""Names a generic read tool returns, or none when it refuses the doctype."""
	try:
		result = read()
	except (PermissionDeniedError, frappe.PermissionError):
		return []
	rows = result.get("rows") if isinstance(result, dict) else result
	return [r["name"] for r in rows or []]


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

	def test_list_steps_answers_an_empty_registry(self):
		from jarvis.agents.api_routines import list_steps

		with _as(USER_A):
			self.assertEqual(list_steps(), {"ok": True, "data": []})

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
