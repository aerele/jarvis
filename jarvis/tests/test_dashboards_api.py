"""Tests for jarvis.chat.dashboards_api - the SPA-facing Dashboards endpoints.

Fixture users: a Jarvis Admin, two plain jarvis users, plus Administrator as
the SM tier. A hermetic Query Report fixture (over ToDo) backs the run_report
paths. Every dashboard / ToDo / conversation created here is tracked and
deleted in tearDown; no LLM/network calls anywhere on these paths.
"""

import inspect
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat.api import search_workspace, send_message
from jarvis.chat.dashboards_api import (
	dashboard_for_conversation,
	delete_dashboard,
	get_dashboard,
	get_dashboards_caps,
	list_dashboard_conversations,
	list_dashboards_page,
	preview_dashboard_source,
	resolve_filter_defaults,
	run_dashboard_source,
	save_dashboard,
)
from jarvis.permissions import (
	JARVIS_ADMIN_ROLE,
	JARVIS_SKILL_REVIEWER_ROLE,
	JARVIS_USER_ROLE,
	ensure_jarvis_admin_role,
	ensure_jarvis_user_role,
)
from jarvis.tests._gateway_fixtures import install_synthetic_runtime_profile
from jarvis.tests.test_dashboard_filters import company_defaults


def setUpModule():
	install_synthetic_runtime_profile()


DASHBOARD = "Jarvis Dashboard"

ADMIN_USER = "jarvis-dashapi-admin@example.com"
PLAIN_A = "jarvis-dashapi-user-a@example.com"
PLAIN_B = "jarvis-dashapi-user-b@example.com"
ROLE_VIEWER = "jarvis-dashapi-role-viewer@example.com"
CUSTOM_ROLE = "Jarvis Dash Test Role"

REPORT_NAME = "Jarvis Dash Test Report"
PREPARED_REPORT_NAME = "Jarvis Dash Prepared Report"

_GET_LIST_SPEC = {"doctype": "ToDo", "fields": ["name", "description"], "limit": 10}

_HTML_WITH_BLOCK = (
	'<div id="app"></div>\n'
	'<script type="application/json" id="jarvis-sources">'
	'{"sources": [{"source_name": "todos", "tool": "get_list", '
	'"spec": {"doctype": "ToDo", "fields": ["name", "description"], "limit": 10}}]}'
	"</script>"
)

FILTER_HTML = (
	"<h1>data</h1>"
	'<script type="application/json" id="jarvis-filters">'
	'{"filters": [{"fieldname": "assignee", "label": "Assigned to", "fieldtype": "Link", "options": "User"}]}'
	"</script>"
)
TODO_SRC_FILTERED = {
	"source_name": "todos",
	"tool": "get_list",
	"spec": {
		"doctype": "ToDo",
		"fields": ["name", "allocated_to"],
		"filters": {"allocated_to": {"$filter": "assignee"}},
	},
}
TODO_SRC_PLAIN = {"source_name": "todos", "tool": "get_list", "spec": {"doctype": "ToDo", "fields": ["name"]}}


def _ensure_user(email: str, roles: list[str]) -> None:
	"""Create the fixture user if missing; idempotent."""
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "DashApi",
				"last_name": "Test",
				"enabled": 1,
				"send_welcome_email": 0,
				"user_type": "System User",
			}
		).insert(ignore_permissions=True)
	doc = frappe.get_doc("User", email)
	doc.add_roles(*roles)
	frappe.db.commit()


def _ensure_custom_role() -> None:
	if not frappe.db.exists("Role", CUSTOM_ROLE):
		frappe.get_doc(
			{
				"doctype": "Role",
				"role_name": CUSTOM_ROLE,
				"desk_access": 1,
				"is_custom": 1,
			}
		).insert(ignore_permissions=True)


def _ensure_report(name: str, prepared: int) -> None:
	"""Hermetic Query Report over ToDo (is_standard No, runs inline unless
	``prepared``). Idempotent; left in place across tests like the roles."""
	if frappe.db.exists("Report", name):
		return
	frappe.get_doc(
		{
			"doctype": "Report",
			"report_name": name,
			"ref_doctype": "ToDo",
			"report_type": "Query Report",
			"is_standard": "No",
			"query": "select name, description from `tabToDo` order by creation desc limit 5",
			"prepared_report": prepared,
			"disabled": 0,
		}
	).insert(ignore_permissions=True)


class _DashboardsApiTestCase(FrappeTestCase):
	def setUp(self):
		ensure_jarvis_user_role()
		ensure_jarvis_admin_role()
		_ensure_custom_role()
		_ensure_user(ADMIN_USER, [JARVIS_ADMIN_ROLE, JARVIS_USER_ROLE, CUSTOM_ROLE])
		_ensure_user(PLAIN_A, [JARVIS_USER_ROLE])
		_ensure_user(PLAIN_B, [JARVIS_USER_ROLE])
		_ensure_user(ROLE_VIEWER, [JARVIS_USER_ROLE, CUSTOM_ROLE])
		_ensure_report(REPORT_NAME, prepared=0)
		_ensure_report(PREPARED_REPORT_NAME, prepared=1)
		frappe.db.commit()
		self._orig_user = frappe.session.user
		self._dashboards: list[str] = []
		self._todos: list[str] = []
		self._convs: list[str] = []
		self._user_perms: list[str] = []

	def tearDown(self):
		frappe.set_user(self._orig_user)
		for name in self._user_perms:
			if frappe.db.exists("User Permission", name):
				frappe.delete_doc("User Permission", name, ignore_permissions=True, force=True)
		if self._user_perms:
			frappe.clear_cache(user=PLAIN_A)
		for name in self._dashboards:
			if frappe.db.exists(DASHBOARD, name):
				frappe.delete_doc(DASHBOARD, name, ignore_permissions=True, force=True)
		for name in self._todos:
			if frappe.db.exists("ToDo", name):
				frappe.delete_doc("ToDo", name, ignore_permissions=True, force=True)
		for name in self._convs:
			frappe.db.delete("Jarvis Chat Message", {"conversation": name})
			if frappe.db.exists("Jarvis Conversation", name):
				frappe.delete_doc("Jarvis Conversation", name, ignore_permissions=True, force=True)
		frappe.db.commit()

	def _save(self, payload: dict) -> dict:
		r = save_dashboard(frappe.as_json(payload))
		self._dashboards.append(r["data"]["name"])
		return r["data"]

	def _mk_static(self, user: str, title: str | None = None, **extra) -> dict:
		frappe.set_user(user)
		return self._save(
			{
				"dashboard_title": title or f"dash-{frappe.generate_hash(length=8)}",
				"html": "<h1>hello</h1>",
				**extra,
			}
		)

	def _mk_connected(self, user: str, sources: list, title: str | None = None) -> dict:
		frappe.set_user(user)
		return self._save(
			{
				"dashboard_title": title or f"dash-{frappe.generate_hash(length=8)}",
				"html": "<h1>data</h1>",
				"sources": sources,
			}
		)

	def _mk_todo(self, user: str, description: str = "dash test todo") -> str:
		todo = frappe.get_doc(
			{
				"doctype": "ToDo",
				"description": description,
				"allocated_to": user,
			}
		).insert(ignore_permissions=True)
		self._todos.append(todo.name)
		frappe.db.commit()
		return todo.name


class TestCaps(_DashboardsApiTestCase):
	def test_caps_shape_plain_vs_admin(self):
		frappe.set_user(PLAIN_A)
		data = get_dashboards_caps()["data"]
		self.assertEqual(data["creatable_scopes"], ["User"])
		self.assertEqual(data["manageable_roles"], [])
		self.assertEqual(data["max_sources"], 12)
		self.assertEqual(data["max_html_chars"], 1_000_000)
		self.assertEqual(data["max_rows"], 2000)
		frappe.set_user(ADMIN_USER)
		data = get_dashboards_caps()["data"]
		self.assertEqual(data["creatable_scopes"], ["Org", "Role", "User"])
		self.assertIn(CUSTOM_ROLE, data["manageable_roles"])


class TestReviewerRoleNotShareable(_DashboardsApiTestCase):
	"""Jarvis Skill Reviewer is a capability role, never a share audience."""

	def setUp(self):
		super().setUp()
		if not frappe.db.exists("Role", JARVIS_SKILL_REVIEWER_ROLE):
			frappe.get_doc(
				{"doctype": "Role", "role_name": JARVIS_SKILL_REVIEWER_ROLE, "desk_access": 1}
			).insert(ignore_permissions=True)
		_ensure_user(ADMIN_USER, [JARVIS_SKILL_REVIEWER_ROLE])

	def test_absent_from_manageable_roles(self):
		from jarvis.chat.dashboard_permissions import manageable_roles

		frappe.set_user("Administrator")
		self.assertNotIn(JARVIS_SKILL_REVIEWER_ROLE, manageable_roles())
		frappe.set_user(ADMIN_USER)
		self.assertNotIn(JARVIS_SKILL_REVIEWER_ROLE, manageable_roles())

	def test_resave_of_existing_reviewer_share_is_refused(self):
		frappe.set_user(ADMIN_USER)
		d = self._save(
			{
				"dashboard_title": "rev share",
				"html": "<h1>x</h1>",
				"scope": "Role",
				"target_role": CUSTOM_ROLE,
			}
		)
		frappe.db.set_value(DASHBOARD, d["name"], "target_role", JARVIS_SKILL_REVIEWER_ROLE)
		with self.assertRaisesRegex(frappe.ValidationError, "cannot target the role"):
			save_dashboard(frappe.as_json({"name": d["name"], "dashboard_title": "renamed"}))

	def test_retargeting_to_reviewer_role_is_refused(self):
		frappe.set_user(ADMIN_USER)
		d = self._save(
			{
				"dashboard_title": "rev retarget",
				"html": "<h1>x</h1>",
				"scope": "Role",
				"target_role": CUSTOM_ROLE,
			}
		)
		with self.assertRaises(frappe.ValidationError):
			save_dashboard(frappe.as_json({"name": d["name"], "target_role": JARVIS_SKILL_REVIEWER_ROLE}))
		with self.assertRaises(frappe.ValidationError):
			save_dashboard(
				frappe.as_json(
					{
						"dashboard_title": "rev new",
						"html": "<h1>x</h1>",
						"scope": "Role",
						"target_role": JARVIS_SKILL_REVIEWER_ROLE,
					}
				)
			)


class TestDashboardList(_DashboardsApiTestCase):
	def test_list_envelope_and_pagination(self):
		prefix = f"page-{frappe.generate_hash(length=6)}"
		for i in range(3):
			self._mk_static(PLAIN_A, title=f"{prefix} {i}")
		frappe.set_user(PLAIN_A)
		page = list_dashboards_page(search=prefix, page_length=2)["data"]
		self.assertEqual(page["total"], 3)
		self.assertEqual(len(page["rows"]), 2)
		self.assertTrue(page["has_more"])
		self.assertEqual(page["start"], 0)
		self.assertEqual(page["page_length"], 2)
		page = list_dashboards_page(search=prefix, start=2, page_length=2)["data"]
		self.assertEqual(len(page["rows"]), 1)
		self.assertFalse(page["has_more"])

	def test_search_by_title(self):
		needle = f"needle-{frappe.generate_hash(length=6)}"
		self._mk_static(PLAIN_A, title=f"{needle} sales")
		self._mk_static(PLAIN_A)
		frappe.set_user(PLAIN_A)
		page = list_dashboards_page(search=needle)["data"]
		self.assertEqual(page["total"], 1)
		self.assertEqual(page["rows"][0]["dashboard_title"], f"{needle} sales")
		self.assertIsInstance(page["rows"][0]["modified"], str)

	def test_filters_scope_type_owner(self):
		prefix = f"filt-{frappe.generate_hash(length=6)}"
		self._mk_static(PLAIN_A, title=f"{prefix} mine")
		self._mk_connected(
			ADMIN_USER,
			[{"source_name": "todos", "tool": "get_list", "spec": _GET_LIST_SPEC}],
			title=f"{prefix} connected",
		)
		frappe.set_user(ADMIN_USER)
		page = list_dashboards_page(
			search=prefix,
			filters=frappe.as_json({"scope": "User", "owner": PLAIN_A}),
		)["data"]
		self.assertEqual([r["dashboard_title"] for r in page["rows"]], [f"{prefix} mine"])
		page = list_dashboards_page(search=prefix, filters=frappe.as_json({"dashboard_type": "Connected"}))[
			"data"
		]
		self.assertEqual([r["dashboard_title"] for r in page["rows"]], [f"{prefix} connected"])
		self.assertRaises(
			frappe.ValidationError,
			list_dashboards_page,
			filters=frappe.as_json({"scope": "Bogus"}),
		)

	def test_unknown_filter_key_throws(self):
		frappe.set_user(PLAIN_A)
		self.assertRaises(
			frappe.ValidationError,
			list_dashboards_page,
			filters=frappe.as_json({"bogus": 1}),
		)

	def test_unknown_sort_field_throws(self):
		frappe.set_user(PLAIN_A)
		self.assertRaises(frappe.ValidationError, list_dashboards_page, sort_field="html")

	def test_list_visibility_excludes_others_private(self):
		prefix = f"vis-{frappe.generate_hash(length=6)}"
		self._mk_static(PLAIN_A, title=f"{prefix} private")
		frappe.set_user(PLAIN_B)
		page = list_dashboards_page(search=prefix)["data"]
		self.assertEqual(page["total"], 0)
		self.assertEqual(page["rows"], [])
		# The admin tier sees it (no visibility splice).
		frappe.set_user(ADMIN_USER)
		page = list_dashboards_page(search=prefix)["data"]
		self.assertEqual(page["total"], 1)


class TestDashboardDetail(_DashboardsApiTestCase):
	def test_get_dashboard_detail(self):
		created = self._mk_connected(
			PLAIN_A, [{"source_name": "todos", "tool": "get_list", "spec": _GET_LIST_SPEC}]
		)
		detail = get_dashboard(created["name"])["data"]
		self.assertEqual(detail["name"], created["name"])
		self.assertEqual(detail["dashboard_type"], "Connected")
		self.assertEqual(detail["scope"], "User")
		self.assertEqual(detail["target_user"], PLAIN_A)
		self.assertEqual(detail["owner"], PLAIN_A)
		self.assertEqual(detail["html"], "<h1>data</h1>")
		self.assertEqual(len(detail["sources"]), 1)
		self.assertEqual(detail["sources"][0]["source_name"], "todos")
		self.assertEqual(detail["sources"][0]["tool"], "get_list")
		self.assertEqual(frappe.parse_json(detail["sources"][0]["spec"]), _GET_LIST_SPEC)
		self.assertIsInstance(detail["modified"], str)
		self.assertTrue(detail["can_edit"])  # owner

	def test_get_dashboard_denied_and_missing(self):
		created = self._mk_static(PLAIN_A)
		frappe.set_user(PLAIN_B)
		self.assertRaises(frappe.PermissionError, get_dashboard, created["name"])
		frappe.clear_messages()
		self.assertRaises(frappe.DoesNotExistError, get_dashboard, "no-such-dash-zz")


class TestSaveDashboard(_DashboardsApiTestCase):
	def test_save_create_static_minimal(self):
		data = self._mk_static(PLAIN_A)
		self.assertEqual(data["dashboard_type"], "Static")
		self.assertEqual(data["scope"], "User")
		self.assertEqual(data["target_user"], PLAIN_A)  # auto-filled
		self.assertEqual(data["owner"], PLAIN_A)
		self.assertEqual(data["sources"], [])

	def test_save_connected_explicit_sources_roundtrip(self):
		data = self._mk_connected(
			PLAIN_A, [{"source_name": "todos", "tool": "get_list", "spec": _GET_LIST_SPEC}]
		)
		self.assertEqual(data["dashboard_type"], "Connected")
		self.assertEqual(len(data["sources"]), 1)
		self.assertIsInstance(data["sources"][0]["spec"], str)
		self.assertEqual(frappe.parse_json(data["sources"][0]["spec"]), _GET_LIST_SPEC)

	def test_save_parses_jarvis_sources_block_from_html(self):
		frappe.set_user(PLAIN_A)
		data = self._save(
			{
				"dashboard_title": f"block-{frappe.generate_hash(length=8)}",
				"html": _HTML_WITH_BLOCK,
			}
		)
		self.assertEqual(data["dashboard_type"], "Connected")
		self.assertEqual([s["source_name"] for s in data["sources"]], ["todos"])
		self.assertEqual(frappe.parse_json(data["sources"][0]["spec"]), _GET_LIST_SPEC)

	def test_save_normalizes_llm_source_dialect(self):
		"""LLM-authored blocks drift toward the tool-call surface: ``id`` for
		source_name, a ``jarvis__`` tool prefix, ``args``/``args.spec`` for
		spec. Save folds them into the canonical child-row shape."""
		frappe.set_user(PLAIN_A)
		html = (
			'<script type="application/json" id="jarvis-sources">'
			'{"sources": [{"id": "todos", "tool": "jarvis__get_list", "refresh": "view", '
			'"args": {"spec": {"doctype": "ToDo", "fields": ["name", "description"], "limit": 10}}}]}'
			"</script>"
		)
		data = self._save(
			{
				"dashboard_title": f"dialect-{frappe.generate_hash(length=8)}",
				"html": html,
			}
		)
		self.assertEqual(data["dashboard_type"], "Connected")
		self.assertEqual([s["source_name"] for s in data["sources"]], ["todos"])
		self.assertEqual(data["sources"][0]["tool"], "get_list")
		self.assertEqual(frappe.parse_json(data["sources"][0]["spec"]), _GET_LIST_SPEC)

	def test_unknown_payload_key_throws(self):
		frappe.set_user(PLAIN_A)
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json({"dashboard_title": "x", "html": "<p>x</p>", "owner": "evil"}),
		)

	def test_bad_tool_throws(self):
		frappe.set_user(PLAIN_A)
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json(
				{
					"dashboard_title": "x",
					"html": "<p>x</p>",
					"sources": [{"source_name": "s", "tool": "run_sql", "spec": {}}],
				}
			),
		)

	def test_non_json_spec_throws(self):
		frappe.set_user(PLAIN_A)
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json(
				{
					"dashboard_title": "x",
					"html": "<p>x</p>",
					"sources": [{"source_name": "s", "tool": "get_list", "spec": "{not json"}],
				}
			),
		)

	def test_bad_query_spec_invalid_op_throws(self):
		frappe.set_user(PLAIN_A)
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json(
				{
					"dashboard_title": "x",
					"html": "<p>x</p>",
					"sources": [
						{
							"source_name": "s",
							"tool": "query",
							"spec": {
								"from": "ToDo",
								"where": [{"field": "status", "op": "regexp", "value": "x"}],
							},
						}
					],
				}
			),
		)

	def test_get_list_unknown_doctype_throws(self):
		frappe.set_user(PLAIN_A)
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json(
				{
					"dashboard_title": "x",
					"html": "<p>x</p>",
					"sources": [
						{
							"source_name": "s",
							"tool": "get_list",
							"spec": {"doctype": "No Such Doctype Zzz"},
						}
					],
				}
			),
		)

	def test_run_report_unknown_report_throws(self):
		frappe.set_user(PLAIN_A)
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json(
				{
					"dashboard_title": "x",
					"html": "<p>x</p>",
					"sources": [
						{
							"source_name": "s",
							"tool": "run_report",
							"spec": {"report_name": "No Such Report Zzz"},
						}
					],
				}
			),
		)

	def test_get_list_bad_order_by_throws(self):
		"""order_by is passed straight to frappe.get_list; a non fieldname-token
		value (injection attempt) must be rejected at save."""
		frappe.set_user(PLAIN_A)
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json(
				{
					"dashboard_title": "x",
					"html": "<p>x</p>",
					"sources": [
						{
							"source_name": "s",
							"tool": "get_list",
							"spec": {"doctype": "ToDo", "order_by": "(select 1)"},
						}
					],
				}
			),
		)

	def test_get_list_good_order_by_saves(self):
		frappe.set_user(PLAIN_A)
		data = self._save(
			{
				"dashboard_title": f"ob-{frappe.generate_hash(length=8)}",
				"html": "<p>x</p>",
				"sources": [
					{
						"source_name": "s",
						"tool": "get_list",
						"spec": {"doctype": "ToDo", "order_by": "modified desc"},
					}
				],
			}
		)
		self.assertEqual(data["sources"][0]["source_name"], "s")

	def test_run_report_prepared_report_rejected(self):
		frappe.set_user(PLAIN_A)
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json(
				{
					"dashboard_title": "x",
					"html": "<p>x</p>",
					"sources": [
						{
							"source_name": "s",
							"tool": "run_report",
							"spec": {"report_name": PREPARED_REPORT_NAME},
						}
					],
				}
			),
		)

	def test_spec_over_32k_throws(self):
		frappe.set_user(PLAIN_A)
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json(
				{
					"dashboard_title": "x",
					"html": "<p>x</p>",
					"sources": [{"source_name": "s", "tool": "get_list", "spec": "x" * 33_000}],
				}
			),
		)

	def test_more_than_12_sources_throws(self):
		frappe.set_user(PLAIN_A)
		sources = [{"source_name": f"s{i}", "tool": "get_list", "spec": _GET_LIST_SPEC} for i in range(13)]
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json({"dashboard_title": "x", "html": "<p>x</p>", "sources": sources}),
		)

	def test_duplicate_source_name_throws(self):
		frappe.set_user(PLAIN_A)
		sources = [
			{"source_name": "dup", "tool": "get_list", "spec": _GET_LIST_SPEC},
			{"source_name": "dup", "tool": "get_list", "spec": _GET_LIST_SPEC},
		]
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json({"dashboard_title": "x", "html": "<p>x</p>", "sources": sources}),
		)

	def test_update_by_non_owner_denied(self):
		created = self._mk_static(PLAIN_A)
		frappe.set_user(PLAIN_B)
		self.assertRaises(
			frappe.PermissionError,
			save_dashboard,
			frappe.as_json({"name": created["name"], "html": "<h1>hijack</h1>"}),
		)

	def test_owner_update_mutates_html(self):
		created = self._mk_static(PLAIN_A)
		frappe.set_user(PLAIN_A)
		updated = save_dashboard(frappe.as_json({"name": created["name"], "html": "<h1>v2</h1>"}))["data"]
		self.assertEqual(updated["html"], "<h1>v2</h1>")
		self.assertEqual(updated["name"], created["name"])

	def test_delete_matrix(self):
		mine = self._mk_static(PLAIN_A)
		frappe.set_user(PLAIN_B)
		self.assertRaises(frappe.PermissionError, delete_dashboard, mine["name"])
		frappe.set_user(PLAIN_A)
		r = delete_dashboard(mine["name"])
		self.assertEqual(r["data"], {"deleted": mine["name"]})
		self.assertFalse(frappe.db.exists(DASHBOARD, mine["name"]))
		# A Jarvis Admin may delete someone else's.
		other = self._mk_static(PLAIN_A)
		frappe.set_user(ADMIN_USER)
		self.assertTrue(delete_dashboard(other["name"])["ok"])
		self.assertFalse(frappe.db.exists(DASHBOARD, other["name"]))


class TestRunDashboardSource(_DashboardsApiTestCase):
	def _shared_restricted_source(self, scope: str, target_role: str = "") -> dict:
		frappe.set_user(ADMIN_USER)
		return self._save(
			{
				"dashboard_title": f"restricted-{frappe.generate_hash(length=8)}",
				"html": "<h1>Shared live dashboard</h1>",
				"scope": scope,
				"target_role": target_role,
				"sources": [
					{
						"source_name": "restricted_scripts",
						"tool": "get_list",
						"spec": {"doctype": "Server Script", "fields": ["name"], "limit": 5},
					}
				],
			}
		)

	def test_get_list_happy_path_envelope(self):
		self._mk_todo(PLAIN_A)
		created = self._mk_connected(
			PLAIN_A, [{"source_name": "todos", "tool": "get_list", "spec": _GET_LIST_SPEC}]
		)
		r = run_dashboard_source(created["name"], "todos")
		self.assertTrue(r["ok"])
		data = r["data"]
		self.assertEqual(data["source_name"], "todos")
		self.assertEqual(data["tool"], "get_list")
		self.assertIsInstance(data["rows"], list)
		self.assertTrue(data["rows"])
		self.assertFalse(data["truncated"])
		self.assertIsInstance(data["took_ms"], int)
		self.assertNotIn("columns", data)

	def test_unknown_source_clean_error(self):
		created = self._mk_connected(
			PLAIN_A, [{"source_name": "todos", "tool": "get_list", "spec": _GET_LIST_SPEC}]
		)
		r = run_dashboard_source(created["name"], "nope")
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "InvalidArgumentError")
		self.assertIn("nope", r["error"]["message"])

	def test_dashboard_read_denied_error(self):
		created = self._mk_connected(
			PLAIN_A, [{"source_name": "todos", "tool": "get_list", "spec": _GET_LIST_SPEC}]
		)
		frappe.set_user(PLAIN_B)
		frappe.clear_messages()
		r = run_dashboard_source(created["name"], "todos")
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "PermissionError")
		self.assertFalse(getattr(frappe.local, "message_log", None))

	def test_in_tool_permission_error_no_leak(self):
		# Server Script is SM-only: the SAVE succeeds (the spec only checks the
		# doctype exists) but the RUN, as the viewing user, must deny cleanly.
		created = self._mk_connected(
			PLAIN_A,
			[
				{
					"source_name": "scripts",
					"tool": "get_list",
					"spec": {"doctype": "Server Script", "limit": 5},
				}
			],
		)
		frappe.set_user(PLAIN_A)
		frappe.clear_messages()
		r = run_dashboard_source(created["name"], "scripts")
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "PermissionError")
		self.assertFalse(getattr(frappe.local, "message_log", None))

	def test_org_shared_live_dashboard_does_not_grant_source_permissions(self):
		"""Sharing the shell widens dashboard visibility, never ERP data access."""
		created = self._shared_restricted_source("Org")
		frappe.set_user(PLAIN_B)
		# The share itself is real: the viewer may read/render the saved document.
		detail = get_dashboard(created["name"])["data"]
		self.assertEqual(detail["scope"], "Org")
		self.assertEqual(detail["dashboard_type"], "Connected")
		self.assertFalse(detail["can_edit"])

		frappe.clear_messages()
		result = run_dashboard_source(created["name"], "restricted_scripts")
		self.assertFalse(result["ok"])
		self.assertEqual(result["error"]["code"], "PermissionError")
		self.assertNotIn("traceback", frappe.as_json(result).lower())
		self.assertFalse(getattr(frappe.local, "message_log", None))

	def test_role_scope_is_checked_before_source_name_or_spec(self):
		created = self._shared_restricted_source("Role", CUSTOM_ROLE)
		frappe.set_user(PLAIN_B)
		with self.assertRaises(frappe.PermissionError):
			get_dashboard(created["name"])
		frappe.clear_messages()
		# Even probing an invented source returns only the dashboard permission
		# boundary, not whether that source exists on a hidden dashboard.
		result = run_dashboard_source(created["name"], "invented")
		self.assertFalse(result["ok"])
		self.assertEqual(result["error"]["code"], "PermissionError")
		self.assertNotIn("invented", result["error"]["message"])

	def test_role_viewer_still_executes_under_their_own_erp_permissions(self):
		created = self._shared_restricted_source("Role", CUSTOM_ROLE)
		frappe.set_user(ROLE_VIEWER)
		detail = get_dashboard(created["name"])["data"]
		self.assertEqual(detail["target_role"], CUSTOM_ROLE)
		self.assertFalse(detail["can_edit"])
		frappe.clear_messages()
		result = run_dashboard_source(created["name"], "restricted_scripts")
		self.assertFalse(result["ok"])
		self.assertEqual(result["error"]["code"], "PermissionError")
		self.assertFalse(getattr(frappe.local, "message_log", None))

	def test_run_report_happy_path_normalized(self):
		self._mk_todo("Administrator")
		frappe.set_user("Administrator")
		created = self._save(
			{
				"dashboard_title": f"rep-{frappe.generate_hash(length=8)}",
				"html": "<h1>report</h1>",
				"sources": [
					{
						"source_name": "rep",
						"tool": "run_report",
						"spec": {"report_name": REPORT_NAME},
					}
				],
			}
		)
		r = run_dashboard_source(created["name"], "rep")
		self.assertTrue(r["ok"])
		data = r["data"]
		self.assertEqual(data["tool"], "run_report")
		self.assertIn("columns", data)
		self.assertIsInstance(data["columns"], list)
		self.assertIsInstance(data["rows"], list)
		self.assertTrue(data["rows"])
		self.assertIsInstance(data["took_ms"], int)

	def test_run_report_prepared_at_runtime_rejected(self):
		# Run-time backstop: a report toggled to prepared AFTER a source was saved
		# must still be rejected. run_report now returns a {prepared_report: True,
		# status: ...} envelope; the tile must not serve it (dashboards_api guards
		# on res.get("prepared_report")).
		self._mk_todo("Administrator")
		frappe.set_user("Administrator")
		created = self._save(
			{
				"dashboard_title": f"rt-{frappe.generate_hash(length=8)}",
				"html": "<h1>rt</h1>",
				"sources": [
					{"source_name": "rep", "tool": "run_report", "spec": {"report_name": REPORT_NAME}}
				],
			}
		)
		frappe.db.set_value("Report", REPORT_NAME, "prepared_report", 1)
		try:
			with patch("frappe.core.doctype.prepared_report.prepared_report.enqueue"):
				r = run_dashboard_source(created["name"], "rep")
		finally:
			frappe.db.set_value("Report", REPORT_NAME, "prepared_report", 0)
		self.assertFalse(r.get("ok"))
		self.assertIn("inline", frappe.as_json(r).lower())

	def test_truncation_cap(self):
		self._mk_todo("Administrator", "truncate one")
		self._mk_todo("Administrator", "truncate two")
		frappe.set_user("Administrator")
		created = self._save(
			{
				"dashboard_title": f"cap-{frappe.generate_hash(length=8)}",
				"html": "<h1>cap</h1>",
				"sources": [
					{
						"source_name": "todos",
						"tool": "get_list",
						"spec": {"doctype": "ToDo", "fields": ["name"], "limit": 100},
					}
				],
			}
		)
		with patch("jarvis.chat.dashboards_api.DASHBOARD_MAX_ROWS", 1):
			r = run_dashboard_source(created["name"], "todos")
		self.assertTrue(r["ok"])
		self.assertEqual(len(r["data"]["rows"]), 1)
		self.assertTrue(r["data"]["truncated"])

	def test_response_never_contains_sql(self):
		# Administrator: ToDo's core permission_query_conditions hook writes a
		# literal `tabToDo`.allocated_to predicate that breaks under the query
		# tool's FROM alias for non-admin users (a pre-existing query-tool
		# limitation, surfaced as an InternalError envelope) — the sql-leak
		# assertion needs a user whose run actually succeeds.
		self._mk_todo("Administrator")
		created = self._mk_connected(
			"Administrator",
			[
				{
					"source_name": "q",
					"tool": "query",
					"spec": {"from": "ToDo", "select": ["name"], "limit": 5},
				}
			],
		)
		r = run_dashboard_source(created["name"], "q")
		self.assertTrue(r["ok"])
		self.assertNotIn("sql", r["data"])
		self.assertNotIn('"sql"', frappe.as_json(r))


class TestSourceCompleteness(_DashboardsApiTestCase):
	"""``complete`` in the run envelope: true only when the source returned every
	matching row. Tag rows (name-only, no side effects) are the seed so counts are
	exact and independent of site data; each test uses its own prefix."""

	def setUp(self):
		super().setUp()
		self._prefixes: list[str] = []

	def tearDown(self):
		for prefix in self._prefixes:
			frappe.db.delete("Tag", {"name": ["like", f"{prefix}%"]})
		frappe.db.commit()
		super().tearDown()

	def _seed(self, count: int, description: str = "") -> str:
		prefix = f"jvcomp-{frappe.generate_hash(length=8)}-"
		self._prefixes.append(prefix)
		now = frappe.utils.now()
		frappe.db.bulk_insert(
			"Tag",
			["name", "creation", "modified", "modified_by", "owner", "description"],
			[
				(f"{prefix}{i:04d}", now, now, "Administrator", "Administrator", description)
				for i in range(count)
			],
		)
		frappe.db.commit()
		return prefix

	def _data(self, tool: str, spec: dict) -> dict:
		created = self._mk_connected("Administrator", [{"source_name": "src", "tool": tool, "spec": spec}])
		r = run_dashboard_source(created["name"], "src")
		self.assertTrue(r["ok"], r)
		return r["data"]

	def _query_spec(self, prefix: str, **extra) -> dict:
		spec = {
			"from": "Tag",
			"select": ["name"],
			"where": [{"field": "name", "op": "like", "value": f"{prefix}%"}],
			"order_by": [{"field": "name", "dir": "asc"}],
		}
		return {**spec, **extra}

	def _list_spec(self, prefix: str, **extra) -> dict:
		return {
			"doctype": "Tag",
			"fields": ["name"],
			"filters": {"name": ["like", f"{prefix}%"]},
			"order_by": "name asc",
			**extra,
		}

	def test_query_with_more_rows_than_the_limit_is_incomplete(self):
		prefix = self._seed(6)
		data = self._data("query", self._query_spec(prefix, limit=5))
		self.assertEqual(len(data["rows"]), 5)
		self.assertIs(data["complete"], False)
		self.assertIs(data["truncated"], False)

	def test_query_that_exactly_fits_the_limit_is_complete(self):
		prefix = self._seed(5)
		data = self._data("query", self._query_spec(prefix, limit=5))
		self.assertEqual(len(data["rows"]), 5)
		self.assertIs(data["complete"], True)

	def test_query_without_a_limit_is_complete_at_100_rows_and_not_at_101(self):
		prefix = self._seed(100)
		spec = self._query_spec(prefix)
		self.assertIs(self._data("query", spec)["complete"], True)
		frappe.db.bulk_insert(
			"Tag",
			["name", "creation", "modified", "modified_by", "owner", "description"],
			[(f"{prefix}9999", frappe.utils.now(), frappe.utils.now(), "Administrator", "Administrator", "")],
		)
		frappe.db.commit()
		data = self._data("query", spec)
		self.assertEqual(len(data["rows"]), 100)
		self.assertIs(data["complete"], False)

	def test_query_exact_fit_wider_than_the_chat_byte_budget_stays_complete(self):
		from jarvis.tools.query import query

		prefix = self._seed(20, description="x" * 3000)
		spec = self._query_spec(prefix, select=["name", "description"], limit=20)
		# Precondition: the chat byte budget marks this exact-fit answer partial.
		self.assertTrue(query(spec, confirm_large=True).get("partial"))
		data = self._data("query", spec)
		self.assertEqual(len(data["rows"]), 20)
		self.assertIs(data["complete"], True)

	def test_query_with_a_non_zero_offset_is_never_complete(self):
		prefix = self._seed(3)
		data = self._data("query", self._query_spec(prefix, limit=5, offset=1))
		self.assertEqual(len(data["rows"]), 2)
		self.assertIs(data["complete"], False)

	def test_get_list_limit_1000_is_complete_at_1000_matches_and_not_at_1001(self):
		prefix = self._seed(1000)
		spec = self._list_spec(prefix, limit=1000)
		data = self._data("get_list", spec)
		self.assertEqual(len(data["rows"]), 1000)
		self.assertIs(data["complete"], True)
		frappe.db.bulk_insert(
			"Tag",
			["name", "creation", "modified", "modified_by", "owner", "description"],
			[(f"{prefix}9999", frappe.utils.now(), frappe.utils.now(), "Administrator", "Administrator", "")],
		)
		frappe.db.commit()
		data = self._data("get_list", spec)
		self.assertEqual(len(data["rows"]), 1000)
		self.assertIs(data["complete"], False)

	def test_get_list_without_a_limit_is_complete_at_20_rows_and_not_at_21(self):
		prefix = self._seed(20)
		spec = self._list_spec(prefix)
		self.assertIs(self._data("get_list", spec)["complete"], True)
		frappe.db.bulk_insert(
			"Tag",
			["name", "creation", "modified", "modified_by", "owner", "description"],
			[(f"{prefix}9999", frappe.utils.now(), frappe.utils.now(), "Administrator", "Administrator", "")],
		)
		frappe.db.commit()
		data = self._data("get_list", spec)
		self.assertEqual(len(data["rows"]), 20)
		self.assertIs(data["complete"], False)

	def test_get_list_denied_requested_field_is_a_permission_error_not_an_empty_complete(self):
		prefix = self._seed(3)
		for fields in (["description"], ["count(description) as total"]):
			created = self._mk_connected(
				"Administrator",
				[
					{
						"source_name": "src",
						"tool": "get_list",
						"spec": self._list_spec(prefix, fields=fields, limit=5),
					}
				],
			)
			# The viewer can read Tag but not its only requested field.
			with (
				patch("jarvis.tools.get_list.get_permitted_fields", return_value=["name"]),
				patch("frappe.get_list", wraps=frappe.get_list) as fetch,
			):
				r = run_dashboard_source(created["name"], "src")
			self.assertFalse(r["ok"], fields)
			self.assertEqual(r["error"]["code"], "PermissionError")
			self.assertEqual(
				r["error"]["message"],
				"You do not have permission to read description used by this data source.",
			)
			self.assertNotIn("complete", frappe.as_json(r))
			# Frappe would drop the field silently: the Tag rows must never be read.
			self.assertEqual([c for c in fetch.call_args_list if c.args[:1] == ("Tag",)], [])

	def test_get_list_virtual_field_is_an_error_not_an_empty_complete(self):
		created = self._mk_connected(
			"Administrator",
			[
				{
					"source_name": "src",
					"tool": "get_list",
					"spec": {"doctype": "Scheduled Job Type", "fields": ["next_execution"], "limit": 5},
				}
			],
		)
		r = run_dashboard_source(created["name"], "src")
		self.assertFalse(r["ok"], r)
		self.assertEqual(r["error"]["code"], "InvalidArgumentError")
		self.assertIn("next_execution", r["error"]["message"])
		self.assertNotIn("complete", frappe.as_json(r))

	def test_get_list_limit_1_is_complete_for_one_match_and_not_for_two(self):
		prefix = self._seed(1)
		spec = self._list_spec(prefix, limit=1)
		self.assertIs(self._data("get_list", spec)["complete"], True)
		prefix = self._seed(2)
		data = self._data("get_list", self._list_spec(prefix, limit=1))
		self.assertEqual(len(data["rows"]), 1)
		self.assertIs(data["complete"], False)

	def test_query_with_an_explicit_zero_offset_is_complete(self):
		prefix = self._seed(3)
		data = self._data("query", self._query_spec(prefix, limit=5, offset=0))
		self.assertEqual(len(data["rows"]), 3)
		self.assertIs(data["complete"], True)

	def test_get_list_reads_a_child_table_through_its_parent(self):
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": f"jvcomp-{frappe.generate_hash(length=6)}",
				"email_ids": [{"email_id": "jvcomp@example.com", "is_primary": 1}],
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Contact", contact.name, force=True, ignore_permissions=True)
		data = self._data(
			"get_list",
			{
				"doctype": "Contact Email",
				"parent_doctype": "Contact",
				"fields": ["email_id"],
				"filters": {"parent": contact.name},
				"limit": 5,
			},
		)
		self.assertEqual([r["email_id"] for r in data["rows"]], ["jvcomp@example.com"])
		self.assertIs(data["complete"], True)

	def test_rows_cut_by_the_dashboard_row_cap_are_never_complete(self):
		prefix = self._seed(3)
		with patch("jarvis.chat.dashboards_api.DASHBOARD_MAX_ROWS", 1):
			data = self._data("get_list", self._list_spec(prefix, limit=5))
		self.assertEqual(len(data["rows"]), 1)
		self.assertIs(data["truncated"], True)
		self.assertIs(data["complete"], False)

	def test_run_report_over_the_row_cap_is_incomplete(self):
		rows = [[i] for i in range(2001)]
		with patch("jarvis.tools.run_report.run_report", return_value={"result": rows, "columns": ["n"]}):
			created = self._mk_connected(
				"Administrator",
				[{"source_name": "src", "tool": "run_report", "spec": {"report_name": REPORT_NAME}}],
			)
			data = run_dashboard_source(created["name"], "src")["data"]
		self.assertEqual(len(data["rows"]), 2000)
		self.assertIs(data["truncated"], True)
		self.assertIs(data["complete"], False)

	def test_run_report_with_exactly_the_row_cap_is_complete(self):
		rows = [[i] for i in range(2000)]
		with patch("jarvis.tools.run_report.run_report", return_value={"result": rows, "columns": ["n"]}):
			created = self._mk_connected(
				"Administrator",
				[{"source_name": "src", "tool": "run_report", "spec": {"report_name": REPORT_NAME}}],
			)
			data = run_dashboard_source(created["name"], "src")["data"]
		self.assertEqual(len(data["rows"]), 2000)
		self.assertIs(data["truncated"], False)
		self.assertIs(data["complete"], True)

	def test_run_report_within_the_row_cap_is_complete(self):
		self._mk_todo("Administrator")
		created = self._mk_connected(
			"Administrator",
			[{"source_name": "src", "tool": "run_report", "spec": {"report_name": REPORT_NAME}}],
		)
		data = run_dashboard_source(created["name"], "src")["data"]
		self.assertIs(data["truncated"], False)
		self.assertIs(data["complete"], True)


class TestWorkspaceSearchAndContext(_DashboardsApiTestCase):
	def test_search_workspace_dashboard_hit(self):
		marker = f"zzdashfind{frappe.generate_hash(length=6)}"
		mine = self._mk_static(PLAIN_A, title=f"{marker} alpha")
		theirs = self._mk_static(PLAIN_B, title=f"{marker} secret")
		frappe.set_user(PLAIN_A)
		groups = search_workspace(search=marker)["groups"]
		dash = next((g for g in groups if g["key"] == "dashboards"), None)
		self.assertIsNotNone(dash)
		self.assertEqual(dash["title"], "Dashboards")
		names = [i["name"] for i in dash["items"]]
		self.assertIn(f"dashboard::{mine['name']}", names)
		self.assertNotIn(f"dashboard::{theirs['name']}", names)
		item = next(i for i in dash["items"] if i["name"] == f"dashboard::{mine['name']}")
		self.assertEqual(item["suffix"], "Dashboard")
		self.assertEqual(item["spa_route"], f"/dashboards/{mine['name']}")
		self.assertNotIn("route", item)

	def test_send_message_context_dashboards_allowlist(self):
		frappe.set_user(PLAIN_A)
		conv = frappe.get_doc(
			{
				"doctype": "Jarvis Conversation",
				"title": "dash ctx test",
			}
		).insert(ignore_permissions=True)
		self._convs.append(conv.name)
		ordinary = frappe.get_doc(
			{
				"doctype": "Jarvis Conversation",
				"title": "ordinary ctx test",
			}
		).insert(ignore_permissions=True)
		self._convs.append(ordinary.name)
		with (
			patch("jarvis.chat.api.validate_can_send", return_value=(True, "")),
			patch("jarvis.chat.api._dispatch_turn") as disp,
			# This asserts the context/dashboards allow-list forwarding at the
			# ``_dispatch_turn`` boundary. Since the Relay Pump's default-ON inversion,
			# ``send_message`` routes an absent-flag managed bench (patterntest AND a
			# fresh CI site) through ``accept_or_queue``'s pump branch, which leaves the
			# turn queued and NEVER invokes the ``_dispatch_turn`` dispatch callback — so
			# the mock stayed uncalled and ``call_args`` was None. Pin the pure-legacy
			# route (``turn_machine_enabled()`` -> False) so ``send_message`` calls
			# ``_dispatch_turn`` directly and the forwarding contract is exercised.
			patch("jarvis.chat.admission.turn_machine_enabled", return_value=False),
		):
			r = send_message(
				conv.name,
				"build me a dashboard",
				context=frappe.as_json({"page": "dashboards"}),
			)
			self.assertTrue(r["ok"])
			kwargs = disp.call_args[0][0]
			self.assertEqual(kwargs["context"]["page"], "dashboards")
			# A page value outside the allow-list forwards NO context at all on
			# an ordinary thread.  Dashboard threads themselves are intentionally
			# fenced from cross-surface human sends.
			r2 = send_message(
				ordinary.name,
				"hello again",
				context=frappe.as_json({"page": "evil"}),
			)
			self.assertTrue(r2["ok"])
			self.assertNotIn("context", disp.call_args[0][0])
			# Explicit data-mode toggle: the two literal values forward; junk
			# does not.
			r3 = send_message(
				conv.name,
				"make it live",
				context=frappe.as_json({"page": "dashboards", "data_mode": "live"}),
			)
			self.assertTrue(r3["ok"])
			self.assertEqual(disp.call_args[0][0]["context"]["data_mode"], "live")
			r4 = send_message(
				conv.name,
				"make it weird",
				context=frappe.as_json({"page": "dashboards", "data_mode": "weird"}),
			)
			self.assertTrue(r4["ok"])
			self.assertNotIn("data_mode", disp.call_args[0][0]["context"])

	def test_save_unwraps_double_nested_spec(self):
		"""The LLM sometimes wraps the tool's kwargs shape into spec
		({"spec": {"spec": {...}}}); save folds it to the bare argument value."""
		frappe.set_user(PLAIN_A)
		data = self._save(
			{
				"dashboard_title": f"nest-{frappe.generate_hash(length=8)}",
				"html": "<p>x</p>",
				"sources": [
					{
						"source_name": "todos",
						"tool": "get_list",
						"spec": {"spec": dict(_GET_LIST_SPEC)},
					}
				],
			}
		)
		self.assertEqual(frappe.parse_json(data["sources"][0]["spec"]), _GET_LIST_SPEC)

	def test_theme_roundtrip_and_validation(self):
		frappe.set_user(PLAIN_A)
		data = self._save(
			{
				"dashboard_title": f"theme-{frappe.generate_hash(length=8)}",
				"html": "<p>x</p>",
				"theme": "Claude",
			}
		)
		self.assertEqual(data["theme"], "Claude")
		# omitted -> the Jarvis design-language default
		data2 = self._save(
			{
				"dashboard_title": f"theme-{frappe.generate_hash(length=8)}",
				"html": "<p>x</p>",
			}
		)
		self.assertEqual(data2["theme"], "Jarvis")
		# invalid value throws
		self.assertRaises(
			frappe.ValidationError,
			save_dashboard,
			frappe.as_json(
				{
					"dashboard_title": "x",
					"html": "<p>x</p>",
					"theme": "Neon",
				}
			),
		)


class TestOriginPageStamp(_DashboardsApiTestCase):
	"""``Jarvis Conversation.origin_page`` — the durable marker that says a chat
	came from a builder page. Dashboard threads use that marker for isolation."""

	def _conv(self, user: str, title: str = "origin stamp test") -> str:
		frappe.set_user(user)
		conv = frappe.get_doc({"doctype": "Jarvis Conversation", "title": title}).insert(
			ignore_permissions=True
		)
		self._convs.append(conv.name)
		return conv.name

	def _send(self, conv: str, message: str, context: dict | None = None):
		with (
			patch("jarvis.chat.api.validate_can_send", return_value=(True, "")),
			patch("jarvis.chat.api._dispatch_turn"),
			# Same pinning as test_send_message_context_dashboards_allowlist: the
			# pump branch never reaches _dispatch_turn, and the context allow-list
			# (where the stamp lives) runs either way.
			patch("jarvis.chat.admission.turn_machine_enabled", return_value=False),
		):
			return send_message(
				conv,
				message,
				context=frappe.as_json(context) if context is not None else None,
			)

	def _origin(self, conv: str) -> str:
		return frappe.db.get_value("Jarvis Conversation", conv, "origin_page") or ""

	def test_dashboards_send_stamps_the_conversation(self):
		conv = self._conv(PLAIN_A)
		self.assertTrue(self._send(conv, "build me a dashboard", {"page": "dashboards"})["ok"])
		self.assertEqual(self._origin(conv), "dashboards")

	def test_triggers_send_stamps_the_conversation(self):
		# Triggers conversations are stamped too (the marker is data, not a UI
		# decision); only the dashboards button ships in this change.
		conv = self._conv(PLAIN_A)
		self.assertTrue(self._send(conv, "when an invoice is submitted…", {"page": "triggers"})["ok"])
		self.assertEqual(self._origin(conv), "triggers")

	def test_an_ordinary_send_stamps_nothing(self):
		conv = self._conv(PLAIN_A)
		self.assertTrue(self._send(conv, "hello")["ok"])
		self.assertEqual(self._origin(conv), "")
		# a doc-viewing context is not a builder page either
		self.assertTrue(self._send(conv, "what is this?", {"doctype": "ToDo", "name": "x"})["ok"])
		self.assertEqual(self._origin(conv), "")
		# and a page outside the allow-list is dropped whole
		self.assertTrue(self._send(conv, "hi", {"page": "evil"})["ok"])
		self.assertEqual(self._origin(conv), "")

	def test_an_older_conversation_self_heals_on_the_next_builder_send(self):
		# No backfill patch exists (the origin was never persisted before this
		# field), so the stamp has to happen on EVERY qualifying send, not only
		# at creation.
		conv = self._conv(PLAIN_A)
		self.assertTrue(self._send(conv, "first, before the field existed")["ok"])
		self.assertEqual(self._origin(conv), "")
		self.assertTrue(self._send(conv, "now from the builder", {"page": "dashboards"})["ok"])
		self.assertEqual(self._origin(conv), "dashboards")

	def test_a_builder_thread_cannot_be_taken_over_by_another_surface(self):
		conv = self._conv(PLAIN_A)
		self.assertTrue(self._send(conv, "build me a dashboard", {"page": "dashboards"})["ok"])
		before = frappe.db.count("Jarvis Chat Message", {"conversation": conv})
		out = self._send(conv, "and again", {"page": "triggers"})
		self.assertFalse(out["ok"])
		self.assertIn("Dashboard Builder", out["reason"])
		self.assertEqual(frappe.db.count("Jarvis Chat Message", {"conversation": conv}), before)
		self.assertEqual(self._origin(conv), "dashboards")

	def test_main_chat_cannot_post_into_a_dashboard_thread(self):
		conv = self._conv(PLAIN_A)
		self.assertTrue(self._send(conv, "build me a dashboard", {"page": "dashboards"})["ok"])
		out = self._send(conv, "continue from /c")
		self.assertFalse(out["ok"])
		self.assertIn("Dashboard Builder", out["reason"])

	def test_get_conversation_returns_origin_page(self):
		from jarvis.chat.api import get_conversation

		conv = self._conv(PLAIN_A)
		frappe.set_user(PLAIN_A)
		self.assertEqual(get_conversation(conv)["conversation"]["origin_page"], "")
		self._send(conv, "build me a dashboard", {"page": "dashboards"})
		frappe.set_user(PLAIN_A)
		self.assertEqual(get_conversation(conv)["conversation"]["origin_page"], "dashboards")

	def test_the_stamp_survives_an_admission_rollback(self):
		"""``admission.accept_or_queue`` rolls back on its overload-reject and
		duplicate-replay paths. The stamp rides the conversation's own
		save+commit, which happens BEFORE that call, so a busy site cannot
		silently drop it (it would otherwise only self-heal on a later send).

		accept_or_queue is stubbed rather than driven: reaching the real
		overload branch needs the shard/conversation locks plus a site whose
		predispatch state says machine-active. What matters here is only that
		the rollback lands AFTER the stamp is committed, which the stub
		reproduces exactly (admission.py rolls back and returns this shape).
		"""
		conv = self._conv(PLAIN_A)

		def _reject(**kwargs):
			frappe.db.rollback()
			return {"ok": False, "overloaded": True, "reason": "busy"}

		def _duplicate(**kwargs):
			frappe.db.rollback()
			return {"ok": True, "dispatched": False, "duplicate": True, "queued_position": None}

		for stub, expect_ok in ((_reject, False), (_duplicate, True)):
			frappe.db.set_value("Jarvis Conversation", conv, "origin_page", "", update_modified=False)
			frappe.db.commit()
			frappe.set_user(PLAIN_A)
			with (
				patch("jarvis.chat.api.validate_can_send", return_value=(True, "")),
				patch("jarvis.chat.admission.turn_machine_enabled", return_value=True),
				patch("jarvis.chat.admission.shard_overloaded", return_value=False),
				patch("jarvis.chat.admission.accept_or_queue", side_effect=stub),
			):
				out = send_message(
					conv, "build me a dashboard", context=frappe.as_json({"page": "dashboards"})
				)
			self.assertEqual(out["ok"], expect_ok)
			self.assertEqual(self._origin(conv), "dashboards")


class TestDashboardConversationList(_DashboardsApiTestCase):
	def _conv(
		self,
		user: str,
		*,
		origin: str = "dashboards",
		with_message: bool = True,
		status: str = "Active",
		canvas: bool = False,
	) -> tuple[str, str]:
		frappe.set_user(user)
		conv = frappe.get_doc(
			{
				"doctype": "Jarvis Conversation",
				"title": f"history-{frappe.generate_hash(length=6)}",
				"status": status,
				"origin_page": origin,
			}
		).insert(ignore_permissions=True)
		self._convs.append(conv.name)
		message = ""
		if with_message:
			msg = frappe.get_doc(
				{
					"doctype": "Jarvis Chat Message",
					"conversation": conv.name,
					"seq": 1,
					"role": "assistant",
					"content": "built",
					"canvas": (
						frappe.as_json([{"type": "html", "name": "documents/history/index.html"}])
						if canvas
						else None
					),
				}
			).insert(ignore_permissions=True)
			message = msg.name
		frappe.db.commit()
		return conv.name, message

	def test_returns_only_owned_nonempty_active_dashboard_threads(self):
		wanted, canvas_message = self._conv(PLAIN_A, canvas=True)
		ordinary, _ = self._conv(PLAIN_A, origin="")
		trigger, _ = self._conv(PLAIN_A, origin="triggers")
		empty, _ = self._conv(PLAIN_A, with_message=False)
		archived, _ = self._conv(PLAIN_A, status="Archived")
		foreign, _ = self._conv(PLAIN_B)
		dashboard = self._mk_static(PLAIN_A, title="History dashboard", source_conversation=wanted)

		frappe.set_user(PLAIN_A)
		rows = list_dashboard_conversations()["data"]["rows"]
		by_name = {row["name"]: row for row in rows}
		self.assertIn(wanted, by_name)
		for hidden in (ordinary, trigger, empty, archived, foreign):
			self.assertNotIn(hidden, by_name)
		self.assertEqual(by_name[wanted]["dashboard_name"], dashboard["name"])
		self.assertEqual(by_name[wanted]["dashboard_title"], "History dashboard")
		self.assertEqual(by_name[wanted]["last_canvas_message"], canvas_message)

		# Exact lookup is what notification/Approval Board deep-links use. It is
		# still namespace- and owner-scoped, independent of the bounded menu page.
		self.assertEqual(list_dashboard_conversations(wanted)["data"]["rows"][0]["name"], wanted)
		self.assertEqual(list_dashboard_conversations(ordinary)["data"]["rows"], [])
		self.assertEqual(list_dashboard_conversations(foreign)["data"]["rows"], [])


class TestDashboardForConversation(_DashboardsApiTestCase):
	"""The lookup behind main chat's "Open in Dashboards": saved dashboard ->
	open it in place; nothing saved -> the builder promotes the transcript's
	canvas instead. ``{}`` is an ordinary answer, not an error."""

	def _conv(self, user: str) -> str:
		frappe.set_user(user)
		conv = frappe.get_doc({"doctype": "Jarvis Conversation", "title": "dash build"}).insert(
			ignore_permissions=True
		)
		self._convs.append(conv.name)
		return conv.name

	def test_owner_gets_the_dashboard_built_from_the_conversation(self):
		conv = self._conv(PLAIN_A)
		d = self._mk_static(PLAIN_A, title="from chat", source_conversation=conv)
		frappe.set_user(PLAIN_A)
		out = dashboard_for_conversation(conv)
		self.assertTrue(out["ok"])
		self.assertEqual(out["data"]["name"], d["name"])
		self.assertEqual(out["data"]["dashboard_title"], "from chat")
		# `creation` travels so the caller can compare it against the clicked
		# message's own creation (a later build must not open the older row).
		self.assertEqual(
			out["data"]["creation"],
			str(frappe.db.get_value(DASHBOARD, d["name"], "creation")),
		)

	def test_no_saved_dashboard_is_an_empty_answer(self):
		conv = self._conv(PLAIN_A)
		frappe.set_user(PLAIN_A)
		self.assertEqual(dashboard_for_conversation(conv)["data"], {})

	def test_editing_an_older_dashboard_does_not_promote_it_over_a_newer_one(self):
		# `creation desc`, not `modified desc`: merely touching the old row must
		# not put it back in front of one built after it.
		conv = self._conv(PLAIN_A)
		older = self._mk_static(PLAIN_A, title="older", source_conversation=conv)
		newer = self._mk_static(PLAIN_A, title="newer", source_conversation=conv)
		frappe.db.set_value(
			DASHBOARD, older["name"], "creation", "2020-01-01 00:00:00", update_modified=False
		)
		frappe.db.set_value(
			DASHBOARD, newer["name"], "creation", "2020-01-02 00:00:00", update_modified=False
		)
		frappe.db.set_value(
			DASHBOARD, older["name"], "modified", "2099-01-01 00:00:00", update_modified=False
		)
		frappe.set_user(PLAIN_A)
		self.assertEqual(dashboard_for_conversation(conv)["data"]["name"], newer["name"])

	def test_another_users_org_dashboard_bound_to_this_conversation_is_ignored(self):
		# `source_conversation` is a client-settable payload field with no
		# ownership validation, and an Org-scope row is visible to everyone -
		# so without the owner filter, a row bound to A's conversation id by
		# somebody else would answer A's "Open in Dashboards".
		conv = self._conv(PLAIN_A)
		planted = self._mk_static(ADMIN_USER, title="planted", scope="Org", source_conversation=conv)
		frappe.set_user(PLAIN_A)
		# visible to A (Org scope), and still not the answer
		self.assertTrue(frappe.get_list(DASHBOARD, filters={"name": planted["name"]}))
		self.assertEqual(dashboard_for_conversation(conv)["data"], {})
		# A's own save wins outright, even though the plant is newer
		mine = self._mk_static(PLAIN_A, title="mine", source_conversation=conv)
		frappe.db.set_value(DASHBOARD, mine["name"], "creation", "2020-01-01 00:00:00", update_modified=False)
		frappe.set_user(PLAIN_A)
		self.assertEqual(dashboard_for_conversation(conv)["data"]["name"], mine["name"])

	def test_another_users_conversation_is_a_permission_error(self):
		conv = self._conv(PLAIN_A)
		self._mk_static(PLAIN_A, title="theirs", source_conversation=conv)
		frappe.set_user(PLAIN_B)
		self.assertRaises(frappe.PermissionError, dashboard_for_conversation, conv)

	def test_a_dashboard_out_of_the_callers_scope_reads_as_none(self):
		# The conversation is A's, but the dashboard bound to it is B's private
		# one: A must get "nothing saved", not B's title.
		conv = self._conv(PLAIN_A)
		self._mk_static(PLAIN_B, title="not for A", source_conversation=conv)
		frappe.set_user(PLAIN_A)
		self.assertEqual(dashboard_for_conversation(conv)["data"], {})

	def test_a_missing_conversation_does_not_exist(self):
		frappe.set_user(PLAIN_A)
		self.assertRaises(frappe.DoesNotExistError, dashboard_for_conversation, "no-such-conversation")


class TestDashboardFiltersSave(_DashboardsApiTestCase):
	def test_filters_parsed_from_html_and_returned_in_detail(self):
		frappe.set_user(PLAIN_A)
		d = self._save({"dashboard_title": "f1", "html": FILTER_HTML, "sources": [TODO_SRC_FILTERED]})
		self.assertEqual(d["dashboard_type"], "Connected")
		self.assertEqual(
			d["filters"],
			[
				{
					"fieldname": "assignee",
					"label": "Assigned to",
					"fieldtype": "Link",
					"options": "User",
					"reqd": 0,
					"default": "",
				}
			],
		)
		rows = frappe.get_all(
			"Jarvis Dashboard Filter", filters={"parent": d["name"]}, fields=["fieldname", "options"]
		)
		self.assertEqual(rows, [{"fieldname": "assignee", "options": "User"}])

	def test_filters_on_static_rejected(self):
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.ValidationError):
			save_dashboard(frappe.as_json({"dashboard_title": "f2", "html": FILTER_HTML}))

	def test_unused_filter_rejected(self):
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.ValidationError):
			save_dashboard(
				frappe.as_json({"dashboard_title": "f3", "html": FILTER_HTML, "sources": [TODO_SRC_PLAIN]})
			)

	def test_undeclared_placeholder_rejected(self):
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.ValidationError):
			save_dashboard(
				frappe.as_json(
					{"dashboard_title": "f4", "html": "<h1>x</h1>", "sources": [TODO_SRC_FILTERED]}
				)
			)

	def test_placeholder_in_structural_slot_rejected(self):
		frappe.set_user(PLAIN_A)
		bad = {
			"source_name": "t",
			"tool": "get_list",
			"spec": {"doctype": {"$filter": "assignee"}, "fields": ["name"]},
		}
		with self.assertRaises(frappe.ValidationError):
			save_dashboard(frappe.as_json({"dashboard_title": "f5", "html": FILTER_HTML, "sources": [bad]}))

	def test_unknown_def_key_rejected_on_save(self):
		frappe.set_user(PLAIN_A)
		html = FILTER_HTML.replace('"options": "User"', '"options": "User", "bogus": 1')
		with self.assertRaises(frappe.ValidationError):
			save_dashboard(
				frappe.as_json({"dashboard_title": "f7", "html": html, "sources": [TODO_SRC_FILTERED]})
			)

	def test_resave_html_without_block_clears_filters(self):
		frappe.set_user(PLAIN_A)
		d = self._save({"dashboard_title": "f6", "html": FILTER_HTML, "sources": [TODO_SRC_FILTERED]})
		d2 = self._save({"name": d["name"], "html": "<h1>plain</h1>", "sources": [TODO_SRC_PLAIN]})
		self._dashboards.pop()  # same name appended twice
		self.assertEqual(d2["filters"], [])


class TestRunWithFilters(_DashboardsApiTestCase):
	def _dash(self):
		frappe.set_user(PLAIN_A)
		return self._save({"dashboard_title": "run-f", "html": FILTER_HTML, "sources": [TODO_SRC_FILTERED]})

	def test_value_binds_and_empty_drops(self):
		d = self._dash()
		a = self._mk_todo(PLAIN_A)
		frappe.set_user(PLAIN_A)
		r = run_dashboard_source(d["name"], "todos", frappe.as_json({"assignee": PLAIN_A}))
		self.assertTrue(r["ok"], r)
		self.assertIn(a, [row["name"] for row in r["data"]["rows"]])
		r = run_dashboard_source(d["name"], "todos", frappe.as_json({"assignee": "nobody@example.com"}))
		self.assertTrue(r["ok"], r)
		self.assertEqual(r["data"]["rows"], [])
		r = run_dashboard_source(d["name"], "todos", "")
		self.assertTrue(r["ok"], r)
		self.assertIn(a, [row["name"] for row in r["data"]["rows"]])

	def test_unknown_filter_name_is_invalid_argument(self):
		d = self._dash()
		frappe.set_user(PLAIN_A)
		r = run_dashboard_source(d["name"], "todos", frappe.as_json({"other": "x"}))
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "InvalidArgumentError")

	def test_required_empty_returns_filter_required(self):
		frappe.set_user(PLAIN_A)
		html = FILTER_HTML.replace('"options": "User"', '"options": "User", "reqd": 1')
		d = self._save({"dashboard_title": "run-req", "html": html, "sources": [TODO_SRC_FILTERED]})
		r = run_dashboard_source(d["name"], "todos", "")
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "FilterRequired")
		self.assertEqual(r["error"]["fieldname"], "assignee")
		self.assertEqual(r["error"]["message"], "Pick a value for Assigned to to load this data.")

	def test_filter_value_cannot_widen_access(self):
		# Give PLAIN_A a deterministic, non-role-polluted restriction: a User
		# Permission scoping them to their own ToDo `a` alone. This is what
		# the spec asked for (unlike ToDo's owner/allocated defaults, which
		# hold on the role-polluted local site but not on a fresh CI DB).
		# Asking for `b` by filter value must still return nothing.
		d = self._dash()
		a = self._mk_todo(PLAIN_A)
		b = self._mk_todo(PLAIN_B)
		frappe.set_user("Administrator")
		perm = frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": PLAIN_A,
				"allow": "ToDo",
				"for_value": a,
				"apply_to_all_doctypes": 1,
			}
		).insert(ignore_permissions=True)
		self._user_perms.append(perm.name)
		frappe.clear_cache(user=PLAIN_A)
		frappe.cache.hdel("user_permissions", PLAIN_A)

		frappe.set_user(PLAIN_A)
		r = run_dashboard_source(d["name"], "todos", frappe.as_json({"assignee": PLAIN_B}))
		self.assertTrue(r["ok"], r)
		self.assertNotIn(b, [row["name"] for row in r["data"]["rows"]])
		# The same User Permission still lets the permitted record through,
		# proving the exclusion above is the User Permission narrowing access,
		# not a fixture/binding bug.
		r = run_dashboard_source(d["name"], "todos", frappe.as_json({"assignee": PLAIN_A}))
		self.assertTrue(r["ok"], r)
		self.assertIn(a, [row["name"] for row in r["data"]["rows"]])
		# Positive control: the identical filter value DOES match `b` for a
		# session whose own permissions allow it (Administrator bypasses the
		# User Permission restriction). This proves the exclusion above is
		# attributable to PLAIN_A's permissions, not to a fixture/binding bug.
		frappe.set_user("Administrator")
		r = run_dashboard_source(d["name"], "todos", frappe.as_json({"assignee": PLAIN_B}))
		self.assertTrue(r["ok"], r)
		self.assertIn(b, [row["name"] for row in r["data"]["rows"]])

	def test_preview_binds_same_as_runner(self):
		frappe.set_user(PLAIN_A)
		a = self._mk_todo(PLAIN_A)
		defs = frappe.as_json(
			[{"fieldname": "assignee", "label": "Assigned to", "fieldtype": "Link", "options": "User"}]
		)
		r = preview_dashboard_source(
			"get_list", frappe.as_json(TODO_SRC_FILTERED["spec"]), defs, frappe.as_json({"assignee": PLAIN_A})
		)
		self.assertTrue(r["ok"], r)
		self.assertIn(a, [row["name"] for row in r["data"]["rows"]])
		r = preview_dashboard_source(
			"get_list", frappe.as_json({"doctype": "ToDo", "fields": [{"$filter": "assignee"}]}), defs, ""
		)
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "InvalidArgumentError")

	def test_preview_requires_jarvis_user(self):
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			preview_dashboard_source("get_list", "{}", "", "")

	def test_preview_non_list_filter_defs_is_invalid_argument(self):
		frappe.set_user(PLAIN_A)
		r = preview_dashboard_source(
			"get_list", frappe.as_json(TODO_SRC_FILTERED["spec"]), frappe.as_json({"fieldname": "x"}), ""
		)
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "InvalidArgumentError")
		self.assertEqual(r["error"]["message"], "filter_defs must be a JSON array.")


COMPANY_DEF = {
	"fieldname": "company",
	"label": "Company",
	"fieldtype": "Link",
	"options": "Company",
	"default": "$user_default",
}
ITEM_DEF = {"fieldname": "item", "label": "Item", "fieldtype": "Link", "options": "Item", "default": "X"}
COMPANY_SRC = {
	"source_name": "todos",
	"tool": "get_list",
	"spec": {"doctype": "ToDo", "fields": ["name"], "filters": {"owner": {"$filter": "company"}}},
}
COMPANY_HTML = (
	"<h1>data</h1>"
	'<script type="application/json" id="jarvis-filters">'
	+ frappe.as_json({"filters": [COMPANY_DEF]})
	+ "</script>"
)
_LOOKUP_RAISES = patch("frappe.defaults.get_user_default", side_effect=RuntimeError("db down"))


class TestResolveFilterDefaults(_DashboardsApiTestCase):
	def _resolve(self, defs: list) -> dict:
		return resolve_filter_defaults(frappe.as_json(defs))

	def test_returns_only_token_rows(self):
		frappe.set_user(PLAIN_A)
		with company_defaults({PLAIN_A: "Dash Co A"}):
			r = self._resolve([ITEM_DEF, COMPANY_DEF])
		self.assertEqual(r, {"ok": True, "data": {"company": {"status": "ok", "value": "Dash Co A"}}})

	def test_user_without_default_gets_empty_value_with_ok_status(self):
		frappe.set_user(PLAIN_A)
		with company_defaults({PLAIN_A: None}):
			r = self._resolve([COMPANY_DEF])
		self.assertEqual(r["data"], {"company": {"status": "ok", "value": ""}})

	def test_failed_lookup_is_failed_not_empty(self):
		frappe.set_user(PLAIN_A)
		with _LOOKUP_RAISES, patch("jarvis.chat.dashboard_filters.frappe.log_error") as log_error:
			r = self._resolve([COMPANY_DEF])
		self.assertEqual(r, {"ok": True, "data": {"company": {"status": "failed"}}})
		log_error.assert_called_once()

	def test_invalid_defs_are_invalid_argument(self):
		frappe.set_user(PLAIN_A)
		bad = {**COMPANY_DEF, "fieldtype": "Data"}
		for raw in (frappe.as_json([bad]), frappe.as_json({"a": 1}), "not json"):
			r = resolve_filter_defaults(raw)
			self.assertFalse(r["ok"], raw)
			self.assertEqual(r["error"]["code"], "InvalidArgumentError", raw)

	def test_invalid_defs_return_the_validation_message_and_no_message_log(self):
		frappe.set_user(PLAIN_A)
		frappe.local.message_log = []
		r = self._resolve([{**COMPANY_DEF, "fieldtype": "Data"}])
		self.assertEqual(
			r["error"]["message"], "The filter 'company' has a type that is not supported. Use one of: Link."
		)
		self.assertEqual(frappe.local.message_log, [])

	def test_unknown_doctype_message_does_not_ride_the_message_log(self):
		frappe.set_user(PLAIN_A)
		frappe.local.message_log = []
		r = self._resolve([{**COMPANY_DEF, "options": "No Such DocType"}])
		self.assertFalse(r["ok"])
		self.assertEqual(frappe.local.message_log, [])

	def test_two_token_filters_report_a_status_each(self):
		frappe.set_user(PLAIN_A)
		real = frappe.defaults.get_user_default

		def lookup(key, user=None):
			if key == "Item":
				raise RuntimeError("db down")
			return real(key, user)

		item = {**ITEM_DEF, "default": "$user_default"}
		with (
			company_defaults({PLAIN_A: "Dash Co A"}),
			patch("frappe.defaults.get_user_default", side_effect=lookup),
			patch("jarvis.chat.dashboard_filters.frappe.log_error"),
		):
			r = self._resolve([COMPANY_DEF, item])
		self.assertEqual(
			r["data"], {"company": {"status": "ok", "value": "Dash Co A"}, "item": {"status": "failed"}}
		)

	def test_no_user_argument(self):
		self.assertNotIn("user", inspect.signature(resolve_filter_defaults).parameters)
		frappe.set_user(PLAIN_A)
		with self.assertRaises(TypeError):
			resolve_filter_defaults(frappe.as_json([COMPANY_DEF]), user=PLAIN_B)

	def test_uses_the_session_user_only(self):
		with company_defaults({PLAIN_A: "Dash Co A", PLAIN_B: "Dash Co B"}):
			frappe.set_user(PLAIN_A)
			a = self._resolve([COMPANY_DEF])
			frappe.set_user(PLAIN_B)
			b = self._resolve([COMPANY_DEF])
		self.assertEqual(a["data"]["company"]["value"], "Dash Co A")
		self.assertEqual(b["data"]["company"]["value"], "Dash Co B")

	def test_requires_jarvis_user(self):
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			resolve_filter_defaults("[]")


class TestDetailDefaultStatus(_DashboardsApiTestCase):
	def _dash(self) -> dict:
		frappe.set_user(PLAIN_A)
		return self._save({"dashboard_title": "dstat", "html": COMPANY_HTML, "sources": [COMPANY_SRC]})

	def test_token_default_carries_resolved_value_and_ok_status(self):
		d = self._dash()
		with company_defaults({PLAIN_A: "Dash Co A"}):
			f = get_dashboard(d["name"])["data"]["filters"][0]
		self.assertEqual((f["default"], f["default_status"]), ("Dash Co A", "ok"))

	def test_no_default_is_ok_and_empty(self):
		d = self._dash()
		with company_defaults({PLAIN_A: None}):
			f = get_dashboard(d["name"])["data"]["filters"][0]
		self.assertEqual((f["default"], f["default_status"]), ("", "ok"))

	def test_failed_lookup_still_returns_the_detail(self):
		d = self._dash()
		with _LOOKUP_RAISES, patch("jarvis.chat.dashboard_filters.frappe.log_error"):
			r = get_dashboard(d["name"])
		self.assertTrue(r["ok"], r)
		f = r["data"]["filters"][0]
		self.assertEqual((f["default"], f["default_status"]), ("", "failed"))
		self.assertEqual(r["data"]["name"], d["name"])

	def test_failing_error_log_never_breaks_the_detail(self):
		d = self._dash()
		with (
			_LOOKUP_RAISES,
			patch("jarvis.chat.dashboard_filters.frappe.log_error", side_effect=RuntimeError("log down")),
		):
			r = get_dashboard(d["name"])
		self.assertTrue(r["ok"], r)
		self.assertEqual(r["data"]["filters"][0]["default_status"], "failed")

	def test_literal_default_has_no_status(self):
		frappe.set_user(PLAIN_A)
		html = COMPANY_HTML.replace("$user_default", "Dash Co L")
		d = self._save({"dashboard_title": "dlit", "html": html, "sources": [COMPANY_SRC]})
		f = get_dashboard(d["name"])["data"]["filters"][0]
		self.assertEqual(f["default"], "Dash Co L")
		self.assertNotIn("default_status", f)


class TestRunnerUserDefaultToken(_DashboardsApiTestCase):
	def _dash(self, html: str = COMPANY_HTML) -> dict:
		frappe.set_user(PLAIN_A)
		return self._save({"dashboard_title": "rtok", "html": html, "sources": [COMPANY_SRC]})

	def test_token_value_binds_the_resolved_company_never_the_token(self):
		d = self._dash()
		with (
			company_defaults({PLAIN_A: "Dash Co A"}),
			patch("jarvis.chat.dashboards_api._execute_source", return_value=([], None, True)) as run,
		):
			r = run_dashboard_source(d["name"], "todos", frappe.as_json({"company": "$user_default"}))
		self.assertTrue(r["ok"], r)
		self.assertEqual(run.call_args.args[1]["filters"], {"owner": "Dash Co A"})

	def test_failed_lookup_on_required_filter_is_filter_required(self):
		d = self._dash(COMPANY_HTML.replace('"default"', '"reqd": 1, "default"'))
		with _LOOKUP_RAISES, patch("jarvis.chat.dashboard_filters.frappe.log_error"):
			r = run_dashboard_source(d["name"], "todos", frappe.as_json({"company": "$user_default"}))
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "FilterRequired")
		self.assertEqual(r["error"]["fieldname"], "company")

	def test_failed_lookup_on_an_optional_filter_is_filter_required_and_runs_nothing(self):
		d = self._dash()
		with (
			_LOOKUP_RAISES,
			patch("jarvis.chat.dashboard_filters.frappe.log_error"),
			patch("jarvis.chat.dashboards_api._execute_source") as run,
		):
			r = run_dashboard_source(d["name"], "todos", frappe.as_json({"company": "$user_default"}))
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "FilterRequired")
		self.assertEqual(r["error"]["fieldname"], "company")
		run.assert_not_called()

	def test_empty_default_on_a_required_filter_is_filter_required(self):
		d = self._dash(COMPANY_HTML.replace('"default"', '"reqd": 1, "default"'))
		with company_defaults({PLAIN_A: None}):
			r = run_dashboard_source(d["name"], "todos", frappe.as_json({"company": "$user_default"}))
		self.assertEqual(r["error"]["code"], "FilterRequired")
		self.assertEqual(r["error"]["fieldname"], "company")


class TestPreviewUserDefaultToken(_DashboardsApiTestCase):
	def _preview(self, defs: list, filters: dict) -> dict:
		frappe.set_user(PLAIN_A)
		return preview_dashboard_source(
			"get_list", frappe.as_json(COMPANY_SRC["spec"]), frappe.as_json(defs), frappe.as_json(filters)
		)

	def test_token_value_binds_the_resolved_company_never_the_token(self):
		with (
			company_defaults({PLAIN_A: "Dash Co A"}),
			patch("jarvis.chat.dashboards_api._execute_source", return_value=([], None, True)) as run,
		):
			r = self._preview([COMPANY_DEF], {"company": "$user_default"})
		self.assertTrue(r["ok"], r)
		self.assertEqual(run.call_args.args[1]["filters"], {"owner": "Dash Co A"})

	def test_failed_lookup_on_required_filter_is_filter_required(self):
		with _LOOKUP_RAISES, patch("jarvis.chat.dashboard_filters.frappe.log_error"):
			r = self._preview([{**COMPANY_DEF, "reqd": 1}], {"company": "$user_default"})
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "FilterRequired")
		self.assertEqual(r["error"]["fieldname"], "company")

	def test_empty_default_on_optional_filter_drops_the_predicate(self):
		with (
			company_defaults({PLAIN_A: None}),
			patch("jarvis.chat.dashboards_api._execute_source", return_value=([], None, True)) as run,
		):
			r = self._preview([COMPANY_DEF], {"company": "$user_default"})
		self.assertTrue(r["ok"], r)
		self.assertEqual(run.call_args.args[1].get("filters"), {})

	def test_plain_values_are_untouched(self):
		with patch("jarvis.chat.dashboards_api._execute_source", return_value=([], None, True)) as run:
			self._preview([COMPANY_DEF], {"company": "Other Co"})
		self.assertEqual(run.call_args.args[1]["filters"], {"owner": "Other Co"})

	def test_failed_lookup_on_an_optional_filter_is_filter_required_and_runs_nothing(self):
		with (
			_LOOKUP_RAISES,
			patch("jarvis.chat.dashboard_filters.frappe.log_error"),
			patch("jarvis.chat.dashboards_api._execute_source") as run,
		):
			r = self._preview([COMPANY_DEF], {"company": "$user_default"})
		self.assertFalse(r["ok"])
		self.assertEqual(r["error"]["code"], "FilterRequired")
		self.assertEqual(r["error"]["fieldname"], "company")
		run.assert_not_called()

	def test_empty_default_on_a_required_filter_is_filter_required(self):
		with company_defaults({PLAIN_A: None}):
			r = self._preview([{**COMPANY_DEF, "reqd": 1}], {"company": "$user_default"})
		self.assertEqual(r["error"]["code"], "FilterRequired")
