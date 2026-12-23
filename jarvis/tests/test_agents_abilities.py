"""Ability levels, connected apps for every agent, and creating an agent in the UI.

Amendments 13 of docs/agents-framework-contract.md. A person picks what an agent can do
("Read only", "Can make changes"), never single tools; the old explicit list stays as
"Custom". Every derived list runs through ``user_agents.effective_tools``, so the
runtime allowlist, ``tool_refusal``, the builder card and the routine check agree.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe

from jarvis import api
from jarvis.agents import api_agents, app_step_guide, builder, card, step_registry
from jarvis.chat import user_agent_sync, user_agents
from jarvis.connectors import broker
from jarvis.exceptions import PermissionDeniedError
from jarvis.patches import v2_33_user_agent_ability_custom, v2_35_agents_files_always_on
from jarvis.tests._user_agent_helpers import DOCTYPE, OTHER, OWNER, _as
from jarvis.tests.test_agents_builder import SALES_ARGS, CardCase
from jarvis.tests.test_agents_card import CONNECTOR, TELEGRAM_KEY, WEB_KEY, AgentCardCase, data
from jarvis.tests.test_confirm_gate import _spy_mint
from jarvis.tools import _agent_run_ctx

READ = user_agents.LEVEL_READ
CHANGE = user_agents.LEVEL_CHANGE
CUSTOM = user_agents.LEVEL_CUSTOM
COMMENT = {"doctype": "ToDo", "name": "x", "content": "Called the customer."}
# A comment the way the core tools make one: a Comment record on the record (Amendments 20).
NEW_COMMENT = {
	"doctype": "Comment",
	"values": {"reference_doctype": "ToDo", "reference_name": "x", "content": "Called the customer."},
}
TELEGRAM_SENTENCE = "Open Jarvis to make changes. On Telegram this agent can only read."
# Minimal arguments that park a card before anything is validated (test_confirm_gate).
LIGHT_WRITES = (
	("add_comment", {"doctype": "ToDo", "name": "x", "content": "c"}),
	("update_comment", {"name": "x", "content": "c"}),
	("add_tag", {"doctype": "ToDo", "name": "x", "tag": "t"}),
	("remove_tag", {"doctype": "ToDo", "name": "x", "tag": "t"}),
	("attach_to_doc", {"file_url": "/f.pdf", "target_doctype": "ToDo", "target_name": "x"}),
	("unassign_from", {"doctype": "ToDo", "name": "x", "user": "u@example.com"}),
)


class AbilityCase(AgentCardCase):
	def setUp(self):
		super().setUp()
		self.addCleanup(_agent_run_ctx.clear_session_key)
		self.addCleanup(self._clear_routine_flags)

	def _clear_routine_flags(self):
		frappe.flags.in_agent_routine = None
		frappe.flags.agent_routine_agent = None

	def level_agent(self, level, owner=OWNER, **values):
		return self.make_agent(owner, tools_json="[]", ability_level=level, enabled=1, **values)

	def park_in_thread(self, agent, tool, args):
		"""``(result, captured mint, conversation)``: ``tool`` called in a new chat of the
		agent, as the agent's web session does. Nothing may run before the confirm."""
		with _as(OWNER):
			conv = user_agents.open_conversation(frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True))
		_agent_run_ctx.set_session_key(frappe.db.get_value("Jarvis Conversation", conv, "session_key"))
		patcher, captured = _spy_mint()
		with _as(OWNER), patch("jarvis.api.dispatch") as disp, patcher:
			r = api._run_tool(tool, dict(args), conversation=conv)
		if tool not in api._DRY_RUN_ON_PARK:
			# create_doc and update_doc run once in the rollback sandbox to build the card.
			self.assertFalse(disp.called, f"{tool} ran before the person confirmed")
		return r, captured, conv

	def connector_with_flags(self, key="afapps", scope="Shared", owner=None):
		"""A ready connector: a safe read, a write, and a read the person switched off."""
		with _as("Administrator"):
			doc = frappe.get_doc(
				{
					"doctype": CONNECTOR,
					"key": key,
					"label": f"AF {key}",
					"scope": scope,
					"enabled": 1,
					"base_url": "https://example.invalid/mcp",
					"last_test_status": "Passed",
					"tools_cache": json.dumps({"tools": []}),
					"allowed_actions": [
						{"action": "list_repos", "allowed": 1, "read_only": 1},
						{"action": "create_issue", "allowed": 1, "read_only": 0},
						{"action": "list_secrets", "allowed": 0, "read_only": 1},
					],
				}
			).insert()
			if owner:
				frappe.db.set_value(CONNECTOR, doc.name, "owner", owner, update_modified=False)
		return doc.name


ROUTINES = sorted(user_agents.ROUTINE_TOOLS)
SETTINGS = list(user_agents.SETTINGS_TOOLS)
CORE_READ = sorted(user_agents.CORE_READ)
CORE_CHANGE = sorted(user_agents.CORE_CHANGE)


class TestAbilityLevels(AbilityCase):
	def test_the_levels_are_the_exact_core_sets(self):
		"""Amendments 20: Read only is the six reading tools, Can make changes adds six."""
		self.assertEqual(
			CORE_READ, ["get_doc", "get_list", "get_report_filters", "get_schema", "query", "run_report"]
		)
		self.assertEqual(
			sorted(set(CORE_CHANGE) - set(CORE_READ)),
			["cancel_doc", "create_doc", "delete_doc", "run_method", "submit_doc", "update_doc"],
		)
		# One level since Amendments 21: a stored "Read only" has the same core 12 as the other.
		self.assertEqual(user_agents.level_tools(READ), CORE_CHANGE)
		self.assertEqual(user_agents.level_tools(CHANGE), CORE_CHANGE)
		self.assertEqual(user_agents.level_tools(CUSTOM), [])
		self.assertEqual((len(CORE_READ), len(CORE_CHANGE)), (6, 12))

	def test_the_core_reads_are_pure_reads_and_the_core_changes_each_ask_first(self):
		for tool in user_agents.CORE_READ:
			with self.subTest(tool=tool):
				self.assertTrue(user_agents.is_pure_read(tool))
		for tool in set(user_agents.CORE_CHANGE) - set(user_agents.CORE_READ):
			with self.subTest(tool=tool):
				self.assertIn(tool, api._GATED_WRITES)
				self.assertIn(tool, user_agents.pickable_tools())
		self.assertFalse(set(user_agents.level_tools(CHANGE)) & set(user_agents.BUILDER_TOOLS))

	def test_the_default_tool_counts(self):
		"""One level (Amendments 21): 12 + routines 2 + its own settings 1 + files 3 = 18 for a stored
		Read only or Can make changes row alike (Amendments 24, 32); memory adds 2."""
		with patch.object(user_agents, "connectors_available", return_value=False):
			read = {"ability_level": READ, "memory_enabled": 0}
			change = {"ability_level": CHANGE, "memory_enabled": 0}
			self.assertEqual(len(user_agents.effective_tools(read)), 18)
			self.assertEqual(len(user_agents.effective_tools(change)), 18)
			self.assertEqual(user_agents.effective_tools(read), user_agents.effective_tools(change))
			self.assertEqual(len(user_agents.effective_tools({**change, "memory_enabled": 1})), 20)
			self.assertEqual(
				user_agents.effective_tools({**change, "memory_enabled": 1})[-2:],
				list(user_agents.MEMORY_TOOLS),
			)

	def test_a_row_without_the_switches_gets_their_defaults(self):
		# Amendments 34: no app list read, no app tools (a new agent has no app).
		with patch.object(user_agents, "connectors_available", return_value=True):
			tools = user_agents.ability_tools({"ability_level": READ})
		self.assertEqual(tools, sorted({*CORE_CHANGE, *ROUTINES, *user_agents.FILES_TOOLS}))

	def test_each_add_on_switch_on_and_off(self):
		on = {"routines_enabled": 1, "apps_enabled": 1, "files_enabled": 1}
		off = {"routines_enabled": 0, "apps_enabled": 0, "files_enabled": 0}
		apps = ["call_connector", "list_connector_actions"]
		files = sorted(user_agents.FILES_TOOLS)
		self.assertEqual(files, ["download_pdf", "export_excel", "read_file"])
		with patch.object(user_agents, "connectors_available", return_value=True):
			for level in (READ, CHANGE):
				# OWNER 2026-12-02: the file tools are always there, whatever files_enabled holds.
				core = sorted(user_agents.level_tools(level) + files)
				row = {"ability_level": level}
				self.assertEqual(user_agents.ability_tools({**row, **off}), core)
				self.assertEqual(
					user_agents.ability_tools({**row, **off, "routines_enabled": 1}), sorted(core + ROUTINES)
				)
				self.assertEqual(
					user_agents.ability_tools({**row, **off, "apps_enabled": 1}), sorted(core + apps)
				)
				self.assertEqual(user_agents.ability_tools({**row, **off, "files_enabled": 1}), core)
				self.assertEqual(user_agents.ability_tools({**row, **on}), sorted(core + ROUTINES + apps))

	def test_the_apps_switch_needs_a_connector_on_the_site(self):
		row = {"ability_level": CHANGE, "apps_enabled": 1, "routines_enabled": 0}
		core = sorted(CORE_CHANGE + list(user_agents.FILES_TOOLS))
		with patch.object(user_agents, "connectors_available", return_value=False):
			self.assertEqual(user_agents.ability_tools(row), core)
		with patch.object(user_agents, "connectors_available", return_value=True):
			self.assertEqual(
				user_agents.ability_tools(row),
				sorted(core + ["call_connector", "list_connector_actions"]),
			)

	def test_a_custom_agent_gets_only_the_routines_add_on(self):
		row = {
			"ability_level": CUSTOM,
			"tools_json": '["get_list"]',
			"routines_enabled": 1,
			"apps_enabled": 1,
			"files_enabled": 1,
			"memory_enabled": 0,
		}
		with patch.object(user_agents, "connectors_available", return_value=True):
			self.assertEqual(user_agents.effective_tools(row), ["get_list", *ROUTINES, *SETTINGS])
		self.assertEqual(user_agents.addon_tools(row), ROUTINES)
		self.assertEqual(user_agents.addon_tools({**row, "routines_enabled": 0}), [])

	def test_domain_packs_have_an_empty_hook(self):
		self.assertEqual(user_agents.DOMAIN_TOOLS, {})
		with patch.dict(user_agents.DOMAIN_TOOLS, {"sales": ("get_stock_balance",)}):
			row = {"ability_level": READ, "domain": "sales", "routines_enabled": 0, "apps_enabled": 0}
			self.assertIn("get_stock_balance", user_agents.ability_tools(row))

	def test_the_core_and_its_extras_fit_the_cap_with_everything_on(self):
		# apps_enabled: the flag the controller keeps on while the agent's app list has an app
		row = {"ability_level": CHANGE, "memory_enabled": 1, "files_enabled": 1, "apps_enabled": 1}
		with patch.object(user_agents, "connectors_available", return_value=True):
			tools = user_agents.effective_tools(row)
		self.assertLessEqual(len(tools), user_agents.MAX_TOOLS)
		self.assertEqual(len(tools), 12 + 2 + 2 + 3 + 1 + 2)

	def test_the_file_tools_are_always_on(self):
		for tool in ("export_excel", "download_pdf"):
			self.assertIn(tool, api._WRITE_TOOLS, tool)
			self.assertNotIn(tool, api._GATED_WRITES, tool)
		for level in (READ, CHANGE):
			agent = self.level_agent(level, agent_name=f"Files {level}")
			key = WEB_KEY.format(agent.agent_id)
			# a new agent has them; so does one whose old stored value is 0
			for stored in (None, 0, 1):
				if stored is not None:
					frappe.db.set_value(DOCTYPE, agent.name, "files_enabled", stored)
				row = frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True)
				self.assertTrue(set(user_agents.FILES_TOOLS) <= set(user_agents.effective_tools(row)))
				for tool in user_agents.FILES_TOOLS:
					self.assertIsNone(user_agents.tool_refusal(key, OWNER, tool), tool)

	def test_a_removed_tool_gets_the_plain_not_set_up_sentence(self):
		change = self.level_agent(CHANGE)
		read = self.level_agent(READ, agent_name="Reader")  # one level now: the same agent
		for tool in ("add_comment", "send_email", "amend_doc", "get_comments", "attach_to_doc"):
			with self.subTest(tool=tool):
				for agent in (change, read):
					out = user_agents.tool_refusal(WEB_KEY.format(agent.agent_id), OWNER, tool)
					want = user_agents.EMAIL_OFF if tool == "send_email" else user_agents.NOT_SET_UP
					self.assertEqual(out, want)
					self.assertNotIn(tool, out)
		self.assertIn("main Jarvis chat", user_agents.NOT_SET_UP)
		self.assertIn("settings", user_agents.NOT_SET_UP)
		# A switched-off add-on says it is switched off, and where.
		frappe.db.set_value(DOCTYPE, change.name, "routines_enabled", 0)
		self.assertEqual(
			user_agents.tool_refusal(WEB_KEY.format(change.agent_id), OWNER, "save_routine"),
			user_agents.ROUTINES_OFF,
		)

	def test_a_blank_or_missing_level_is_custom(self):
		for row in ({}, {"ability_level": ""}, {"ability_level": None}, {"ability_level": "Root"}):
			with self.subTest(row=row):
				self.assertEqual(user_agents.level_of(row), CUSTOM)
		# a row without the switches has the default routines switch: on
		self.assertEqual(
			user_agents.effective_tools({"tools_json": '["get_list"]'}), ["get_list", *ROUTINES, *SETTINGS]
		)

	def test_the_patch_makes_existing_agents_custom_with_their_exact_tools(self):
		picked = self.make_agent(tools_json='["get_doc", "get_list"]')
		empty = self.make_agent(tools_json="[]", ability_level=CUSTOM, agent_name="Empty")
		frappe.db.set_value(DOCTYPE, picked.name, "ability_level", "", update_modified=False)
		frappe.db.set_value(DOCTYPE, empty.name, "ability_level", None, update_modified=False)
		before = {n: frappe.db.get_value(DOCTYPE, n, "tools_json") for n in (picked.name, empty.name)}
		v2_33_user_agent_ability_custom.execute()
		for name, tools in before.items():
			row = frappe.db.get_value(DOCTYPE, name, "*", as_dict=True)
			self.assertEqual(row.ability_level, CUSTOM)
			self.assertEqual(row.tools_json, tools, "no migration may widen an agent")
		stored = frappe.db.get_value(DOCTYPE, empty.name, "*", as_dict=True)
		# team=False: ask_agent follows the Teammates setting, not the level
		tools = user_agents.effective_tools({**stored, "memory_enabled": 0}, team=False)
		self.assertEqual(tools, [*ROUTINES, *SETTINGS])

	def test_a_new_agent_has_the_one_level_unless_it_names_tools(self):
		with _as(OWNER):
			bare = api_agents.create_card("Bare")
			picked = api_agents.create_card("Picked", fields={"tools": ["get_list"]})
		self.assertEqual(bare.ability_level, CHANGE)
		self.assertEqual(picked.ability_level, CUSTOM)
		self.assertEqual(self.make_agent(agent_name="Desk").ability_level, CUSTOM)

	def test_passing_tools_makes_the_agent_custom(self):
		agent = self.level_agent(CHANGE)
		with _as(OWNER):
			api_agents.update_agent(agent.name, ability="read", tools=["get_list"])
		row = frappe.db.get_value(DOCTYPE, agent.name, ["ability_level", "tools_json"], as_dict=True)
		self.assertEqual((row.ability_level, json.loads(row.tools_json)), (CUSTOM, ["get_list"]))
		with _as(OWNER):
			api_agents.update_agent(agent.name, ability="change")
			doc = frappe.get_doc(DOCTYPE, agent.name)
			doc.tools_json = '["get_doc"]'
			doc.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "ability_level"), CUSTOM)

	def test_the_sync_payload_follows_the_level(self):
		agent = self.level_agent(CHANGE)
		entry = next(e for e in user_agent_sync.build_payload() if e["id"] == agent.agent_id)
		row = frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True)
		expected = [user_agents.TOOL_PREFIX + t for t in user_agents.effective_tools(row)]
		self.assertEqual(entry["tools_allow"], expected)
		self.assertIn(user_agents.TOOL_PREFIX + "create_doc", entry["tools_allow"])
		self.assertNotIn(user_agents.TOOL_PREFIX + "add_comment", entry["tools_allow"])
		self.assertNotIn(user_agents.TOOL_PREFIX + "send_email", entry["tools_allow"])
		# A switch saved on the agent reaches the next push.
		frappe.db.set_value(DOCTYPE, agent.name, {"files_enabled": 0, "routines_enabled": 0})
		entry = next(e for e in user_agent_sync.build_payload() if e["id"] == agent.agent_id)
		self.assertIn(user_agents.TOOL_PREFIX + "export_excel", entry["tools_allow"])
		self.assertNotIn(user_agents.TOOL_PREFIX + "save_routine", entry["tools_allow"])


class TestOwnersCase(AbilityCase):
	"""F0 Sales Helper could not add a comment to a Sales Order. With the core tools a comment
	is a Comment record made by ``create_doc`` (Amendments 20)."""

	def test_a_can_make_changes_agent_may_comment_and_the_comment_parks_a_card(self):
		agent = self.level_agent(CHANGE)
		key = WEB_KEY.format(agent.agent_id)
		self.assertIsNone(user_agents.tool_refusal(key, OWNER, "create_doc"))
		r, captured, conv = self.park_in_thread(agent, "create_doc", NEW_COMMENT)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertIsNotNone(captured.get("token"))
		self.assertEqual(captured["kwargs"]["conversation"], conv, "the card belongs to the agent's chat")

	def test_every_change_tool_of_the_level_asks_first_in_a_web_agent_session(self):
		agent = self.level_agent(CHANGE)
		key = WEB_KEY.format(agent.agent_id)
		args = {
			"create_doc": NEW_COMMENT,
			"update_doc": {"doctype": "ToDo", "name": "x", "changes": {"description": "d"}},
			"delete_doc": {"doctype": "ToDo", "name": "x"},
			"submit_doc": {"doctype": "ToDo", "name": "x"},
			"cancel_doc": {"doctype": "ToDo", "name": "x"},
			"run_method": {"method": "frappe.desk.doctype.tag.tag.add_tag", "args": {}},
		}
		for tool in set(user_agents.CORE_CHANGE) - set(user_agents.CORE_READ):
			with self.subTest(tool=tool):
				self.assertIsNone(user_agents.tool_refusal(key, OWNER, tool))
				self.assertIn(tool, api._GATED_WRITES, f"{tool} would run without a card")
				# A fresh chat per tool: one live card per chat.
				r, captured, conv = self.park_in_thread(agent, tool, args[tool])
				self.assertEqual(r["data"]["status"], "pending_confirmation", f"{tool}: {r}")
				self.assertEqual(captured["kwargs"]["conversation"], conv, tool)


class TestTelegramReadsOnly(AbilityCase):
	def setUp(self):
		super().setUp()
		self._start(patch("jarvis.agents.channels.link_refusal", return_value=None))

	def test_a_channel_session_refuses_every_write_and_keeps_reads(self):
		agent = self.level_agent(CHANGE)
		key = TELEGRAM_KEY.format(agent.agent_id)
		for tool in ("add_comment", "create_doc", "send_email", "call_connector"):
			with self.subTest(tool=tool):
				self.assertEqual(user_agents.tool_refusal(key, OWNER, tool), TELEGRAM_SENTENCE)
		for tool in ("get_list", "get_doc", "recall", "remember"):
			with self.subTest(tool=tool):
				self.assertIsNone(user_agents.tool_refusal(key, OWNER, tool))

	def test_a_channel_session_opens_the_file_tools_and_keeps_the_other_exports_read_only(self):
		# OWNER 2026-12-02: files are always on; an export the agent does not have at all stays read only.
		agent = self.level_agent(READ)
		key = TELEGRAM_KEY.format(agent.agent_id)
		with patch("jarvis.agents.channels.link_refusal", return_value=None):
			for tool in user_agents.EXPORT_TOOLS:
				with self.subTest(tool=tool):
					expected = None if tool in user_agents.FILES_TOOLS else TELEGRAM_SENTENCE
					self.assertEqual(user_agents.tool_refusal(key, OWNER, tool), expected)

	def test_a_custom_agent_on_telegram_reads_only_too(self):
		agent = self.make_agent(tools_json='["get_list", "send_email"]', enabled=1)
		key = TELEGRAM_KEY.format(agent.agent_id)
		self.assertEqual(user_agents.tool_refusal(key, OWNER, "send_email"), TELEGRAM_SENTENCE)
		self.assertIsNone(user_agents.tool_refusal(key, OWNER, "get_list"))
		self.assertIsNone(user_agents.tool_refusal(WEB_KEY.format(agent.agent_id), OWNER, "send_email"))


class TestConnectAppsOnce(AbilityCase):
	def setUp(self):
		super().setUp()
		self.conn = self.connector_with_flags()
		self.execute = self._start(patch.object(broker, "_execute", return_value={"content": []}))

	def level_agent(self, level, owner=OWNER, **values):
		"""Amendments 34: these agents have the app on their own list (afapps, and afmine when
		it exists); ``test_agents_app_list`` covers an agent without it."""
		keys = ["afapps"] + (["afmine"] if frappe.db.exists(CONNECTOR, {"key": "afmine"}) else [])
		values.setdefault("apps", [{"app_key": k} for k in keys])
		return super().level_agent(level, owner, **values)

	def call_as(self, user, agent, connector_key, action, key=WEB_KEY):
		_agent_run_ctx.set_session_key(key.format(agent.agent_id))
		with _as(user):
			return broker.call(connector_key, action, {})

	def test_a_read_only_agent_reads_the_persons_apps_without_picking(self):
		agent = self.level_agent(READ)
		self.assertTrue(self.call_as(OWNER, agent, "afapps", "list_repos")["ok"])

	def test_a_stored_read_only_agent_is_the_one_level_and_may_run_a_write_action(self):
		agent = self.level_agent(READ)
		self.assertTrue(self.call_as(OWNER, agent, "afapps", "create_issue")["ok"])

	def test_a_can_make_changes_agent_may_run_a_write_action(self):
		agent = self.level_agent(CHANGE)
		self.assertTrue(self.call_as(OWNER, agent, "afapps", "create_issue")["ok"])

	def test_an_action_switched_off_on_the_connector_is_still_refused(self):
		for level in (READ, CHANGE):
			with self.subTest(level=level):
				agent = self.level_agent(level, agent_name=f"Off {level}")
				out = self.call_as(OWNER, agent, "afapps", "list_secrets")
				self.assertEqual(out["error"]["code"], "action_denied")
		self.execute.assert_not_called()

	def test_shared_user_cannot_use_the_owners_personal_connector(self):
		self.connector_with_flags("afmine", scope="Personal", owner=OWNER)
		agent = self.level_agent(
			CHANGE, visibility="Shared", access=[{"principal_type": "User", "principal": OTHER}]
		)
		out = self.call_as(OTHER, agent, "afmine", "list_repos")
		self.assertEqual(out["error"]["code"], "connector_not_found")
		self.execute.assert_not_called()

	def test_shared_user_uses_their_own_connection(self):
		self.connector_with_flags("afmine", scope="Personal", owner=OWNER)
		theirs = self.connector_with_flags("afmine", scope="Personal", owner=OTHER)
		agent = self.level_agent(
			READ, visibility="Shared", access=[{"principal_type": "User", "principal": OTHER}]
		)
		self.assertTrue(self.call_as(OTHER, agent, "afmine", "list_repos")["ok"])
		self.assertEqual(self.execute.call_args.args[0].name, theirs)

	def test_custom_agents_keep_the_picked_list(self):
		bare = self.make_agent(agent_name="Bare", enabled=1)
		self.assertEqual(
			self.call_as(OWNER, bare, "afapps", "list_repos")["error"]["code"], "action_not_on_agent"
		)
		picked = self.make_agent(
			agent_name="Picked",
			enabled=1,
			connector_actions=[{"connector": self.conn, "action": "create_issue"}],
		)
		self.assertTrue(self.call_as(OWNER, picked, "afapps", "create_issue")["ok"])

	def test_a_routine_run_reads_but_never_writes_through_a_level_agent(self):
		for level in (READ, CHANGE):
			with self.subTest(level=level):
				agent = self.level_agent(level, agent_name=f"Routine {level}")
				_agent_run_ctx.clear_session_key()
				frappe.flags.in_agent_routine = True
				frappe.flags.agent_routine_agent = agent.name
				with _as(OWNER):
					self.assertTrue(broker.call("afapps", "list_repos", {})["ok"])
					out = broker.call("afapps", "create_issue", {})
				self.assertEqual(out["error"]["code"], "action_not_in_routine")
				frappe.flags.agent_routine_agent = None
				with _as(OWNER):
					self.assertFalse(broker.call("afapps", "list_repos", {})["ok"], "no agent: fail closed")
				self._clear_routine_flags()

	def test_a_confirmed_card_follows_the_agent_at_confirm_time(self):
		agent = self.level_agent(CHANGE)
		with _as(OWNER):
			self.assertIsNone(broker.confirm_denial(agent.name, OWNER, "afapps", "create_issue"))
			# the agent became a legacy Custom agent that never picked this action
			frappe.db.set_value(DOCTYPE, agent.name, "ability_level", CUSTOM)
			denied = broker.confirm_denial(agent.name, OWNER, "afapps", "create_issue")
		self.assertIsNotNone(denied)
		self.assertFalse(denied.get("ok", False))

	def test_a_write_action_parks_a_card_for_a_can_make_changes_agent(self):
		agent = self.level_agent(CHANGE)
		args = {"connector": "afapps", "action": "create_issue", "args": {}}
		r, captured, conv = self.park_in_thread(agent, "call_connector", args)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertEqual(captured["kwargs"]["conversation"], conv)
		self.execute.assert_not_called()
		# A stored read only agent is the one level: it parks a card too.
		reader = self.level_agent(READ, agent_name="Reader")
		r, captured, _conv = self.park_in_thread(reader, "call_connector", args)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)

	def test_list_my_apps_shows_only_the_callers_connected_apps(self):
		self.connector_with_flags("afmine", scope="Personal", owner=OTHER)
		with _as("Administrator"):
			untested = frappe.get_doc(
				{
					"doctype": CONNECTOR,
					"key": "afuntested",
					"label": "AF untested",
					"scope": "Shared",
					"enabled": 1,
					"base_url": "https://example.invalid/mcp",
					"allowed_actions": [{"action": "list_repos", "allowed": 1}],
				}
			).insert()
		out = self.api(api_agents.list_my_apps, OWNER)
		self.assertEqual(out["catalogue_route"], "/?settings=connectors")
		mine = [a for a in out["apps"] if a["connector"] in (self.conn, untested.name)]
		self.assertEqual(
			mine, [{"connector": self.conn, "key": "afapps", "label": "AF afapps", "connected": True}]
		)
		self.assertNotIn("AF afmine", [a["label"] for a in out["apps"]])


class TestCreateInTheUi(AbilityCase):
	def test_create_agent_with_job_ability_and_enabled(self):
		dto = self.api(
			api_agents.create_agent,
			OWNER,
			"Sales Helper",
			"star",
			"#112233",
			"Follow up\non open quotes.",
			"change",
			1,
		)
		self.assertTrue(dto["enabled"])
		self.assertEqual(
			(dto["ability"], dto["ability_label"], dto["can_change"]), ("change", "Standard", True)
		)
		self.assertEqual(dto["tools"], user_agents.ability_tools({"ability_level": CHANGE}))
		self.assertTrue(set(CORE_CHANGE) <= set(dto["tools"]))
		brief = dto["instructions"]
		self.assertIn("Follow up on open quotes.", brief)
		# Amendments 21: the persona carries the card rule, the brief only the owner's words.
		self.assertIn("Answer only from data you read.", brief)
		self.assertNotIn("do it right away", brief)
		self.assertIn("Read records and run reports", dto["abilities"])
		self.assertIn(
			"Create, update, delete, submit and cancel records, and run record actions", dto["abilities"]
		)
		self.assertIn("Asks you before it changes anything", dto["abilities"])
		self.assertNotIn("Send email", dto["abilities"])

	def test_create_agent_defaults_to_the_one_level_on_with_the_default_brief(self):
		dto = self.api(api_agents.create_agent, OWNER, "Reader")
		self.assertTrue(dto["enabled"])
		self.assertEqual(dto["instructions"], api_agents.DEFAULT_BRIEF.format(name="Reader"))
		self.assertEqual((dto["ability"], dto["can_change"]), ("change", True))
		self.assertEqual(dto["abilities"][0], "Read records and run reports")
		self.assertNotIn("Send email", dto["abilities"])
		self.assertEqual(
			(dto["routines_enabled"], dto["apps_enabled"], dto["files_enabled"]), (True, False, True)
		)
		off = self.api(api_agents.create_agent, OWNER, "Quiet", enabled=0)
		self.assertFalse(off["enabled"])

	def test_create_agent_ignores_an_ability_and_refuses_a_long_job(self):
		with _as(OWNER):
			ignored = data(api_agents.create_agent("Ignored", ability="custom", enabled=0))
			self.assertEqual(ignored["ability"], "change")
			with self.assertRaises(frappe.ValidationError):
				api_agents.create_agent("Long", job="x" * 2001)
			with self.assertRaises(frappe.ValidationError):
				api_agents.create_agent("Tags", job="<script>")
		self.assertEqual(frappe.db.count(DOCTYPE), 1)

	def test_update_agent_ignores_ability_and_tools_make_it_custom(self):
		dto = self.api(api_agents.create_agent, OWNER, "Mover")
		out = self.api(api_agents.update_agent, OWNER, dto["name"], ability="change")
		self.assertEqual(out["ability"], "change")
		self.assertEqual(
			self.api(api_agents.update_agent, OWNER, dto["name"], ability="everything")["ability"], "change"
		)
		custom = self.api(api_agents.update_agent, OWNER, dto["name"], tools=["get_list", "send_email"])
		self.assertEqual((custom["ability"], custom["ability_label"]), ("custom", CUSTOM))
		# a legacy Custom agent also has the two routine tools (the routines switch is on)
		self.assertEqual(custom["tools"], ["get_list", "send_email", *ROUTINES])
		self.assertEqual(custom["abilities"], ["A custom set of 4 tools"])
		self.assertTrue(custom["can_change"])

	def test_a_shared_user_sees_the_agent_read_only(self):
		agent = self.level_agent(
			READ, visibility="Shared", access=[{"principal_type": "User", "principal": OTHER}]
		)
		dto = self.api(api_agents.get_agent, OTHER, agent.name)
		self.assertEqual((dto["ability"], dto["can_edit"]), ("change", False))
		self.assertEqual(dto["tools"], user_agents.ability_tools({"ability_level": READ}))

	def test_ability_view_lines_name_only_what_is_allowed(self):
		view = card.ability_view({"ability_level": READ}, user_agents.level_tools(READ))
		self.assertEqual(view["abilities"][0], "Read records and run reports")
		self.assertEqual(view["abilities"][-1], "Asks you before it changes anything")
		self.assertFalse(any("comment" in line.lower() for line in view["abilities"]))


class TestRoutineCopy(AbilityCase):
	def test_a_routine_on_a_standard_agent_speaks_without_a_level_word(self):
		for level in (READ, CHANGE):
			self.assertEqual(
				step_registry.missing_tools_sentence(level, ["create_doc"], 4),
				"This agent is not set up for what this routine does. Make the routine in the main Jarvis chat instead.",
			)
			# W76: when the one missing tool is email, the sentence names the email switch instead.
			self.assertEqual(
				step_registry.missing_tools_sentence(level, ["send_email"], 4), user_agents.EMAIL_OFF
			)
		self.assertEqual(
			step_registry.missing_tools_sentence(CUSTOM, ["send_email"], 4),
			"Step 4 needs the send_email tool. Add it to the agent first.",
		)


class TestBuilderLevels(CardCase):
	def test_the_card_shows_the_level_and_its_plain_lines_not_tool_names(self):
		card_, sealed, _token = self.parked("save_agent", {"agent_name": "Changer", "ability": "change"})
		self.assertEqual((card_["ability"], card_["ability_label"]), ("change", "Standard"))
		tools = user_agents.ability_tools({"ability_level": CHANGE})
		self.assertEqual(card_["tools"]["count"], len(tools))
		self.assertEqual(card_["ability_lines"], card.level_lines(CHANGE, tools))
		self.assertEqual((card_["tools"]["read"], card_["tools"]["write"]), ([], []))
		self.assertNotIn("ability", sealed, "one level: nothing to seal")
		self.assertNotIn("tools", sealed)
		with _as(OWNER):
			self.assertEqual(builder.precheck("save_agent", sealed), sealed, "the sealed form is final")

	def test_a_new_agent_without_tools_is_standard_and_explicit_tools_are_custom(self):
		card_, sealed, _token = self.parked("save_agent", {"agent_name": "Plain reader"})
		self.assertEqual(card_["ability_label"], "Standard")
		self.assertNotIn("ability", sealed)
		custom, sealed, _token = self.parked(
			"save_agent", {"agent_name": "Exact", "ability": "change", "tools": ["get_list"]}
		)
		self.assertEqual(custom["ability_label"], CUSTOM)
		self.assertEqual(sealed["tools"], ["get_list"])
		self.assertNotIn("ability", sealed)

	def test_confirmed_save_creates_the_level_and_carries_the_spa_route(self):
		with _as(OWNER):
			r = api.dispatch_confirmed(
				"save_agent", {"agent_name": "Routed", "ability": "change"}, allow_risky=True
			)
		self.assertTrue(r["ok"], r)
		name = r["data"]["name"]
		self.assertEqual(r["data"]["spa_route"], f"/agents?agent={name}")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "ability_level"), CHANGE)

	def test_a_saved_routine_carries_its_agents_spa_route(self):
		agent = self.make_agent(tools_json='["get_list", "send_email"]', enabled=1)
		with _as(OWNER):
			r = api.dispatch_confirmed("save_routine", {"agent": agent.name, **SALES_ARGS}, allow_risky=True)
		self.assertTrue(r["ok"], r)
		self.assertEqual(r["data"]["spa_route"], f"/agents?agent={agent.name}")

	def test_a_mail_routine_on_a_standard_agent_is_refused_without_a_level_word(self):
		reader = self.make_agent(tools_json="[]", ability_level=READ, enabled=1, agent_name="Reader")
		out = self.tool("propose_routine", agent=reader.name, **SALES_ARGS)
		self.assertFalse(out["valid"])
		self.assertEqual(
			out["problems"][0],
			user_agents.EMAIL_OFF + " " + app_step_guide.NO_MAIL,
		)


__all__ = ["data"]


OTHER_AGENT_SENTENCE = "I can only add routines to myself. Open the other agent to change it."


class TestRoutinesFromTheAgentThread(CardCase):
	"""The agent's own web thread may propose and save routines on ITSELF only, owned by
	the person, through the full confirm card, saved off. Never another agent, never
	``save_agent``, never on Telegram or in a routine run, never without the card."""

	def agent(self, level=CHANGE, owner=OWNER, **values):
		if level == CHANGE:
			# The mail routines (SALES_ARGS) send e-mail, which no level has since Amendments 20:
			# a Custom agent with the mail tool stands in for the agent that may send.
			values.setdefault("tools_json", '["get_list", "send_email", "propose_routine", "save_routine"]')
			return self.make_agent(owner, ability_level=CUSTOM, enabled=1, **values)
		return self.make_agent(owner, tools_json="[]", ability_level=level, enabled=1, **values)

	def thread(self, agent, user=OWNER):
		"""Open ``user``'s chat with ``agent`` and act in its web session."""
		with _as(user):
			conv = user_agents.open_conversation(frappe.db.get_value(DOCTYPE, agent.name, "*", as_dict=True))
		_agent_run_ctx.set_session_key(frappe.db.get_value("Jarvis Conversation", conv, "session_key"))
		return conv

	def park_in(self, conv, tool, args, user=OWNER):
		patcher, captured = _spy_mint()
		with _as(user), patch("jarvis.api.dispatch") as disp, patcher:
			r = api._run_tool(tool, dict(args), conversation=conv)
		self.assertFalse(disp.called, "the save ran before the person confirmed")
		kwargs = captured.get("kwargs") or {}
		return r, (kwargs.get("preview") or {}).get("card"), kwargs.get("args"), captured.get("token")

	def test_level_agents_get_the_routine_tools_from_the_switch_never_the_agent_tools(self):
		for level in (READ, CHANGE):
			row = {"ability_level": level}
			self.assertTrue({"propose_routine", "save_routine"} <= set(user_agents.ability_tools(row)), level)
			off = {**row, "routines_enabled": 0}
			self.assertFalse({"propose_routine", "save_routine"} & set(user_agents.ability_tools(off)), level)
			self.assertFalse({"propose_agent", "save_agent"} & set(user_agents.ability_tools(row)), level)
		self.assertLessEqual(
			len(user_agents.ability_tools({"ability_level": CHANGE})) + len(user_agents.MEMORY_TOOLS),
			user_agents.MAX_TOOLS,
		)
		pickable = user_agents.pickable_tools()
		self.assertTrue({"propose_routine", "save_routine"} <= set(pickable))
		self.assertFalse({"propose_agent", "save_agent"} & set(pickable))

	def test_agent_thread_proposes_a_routine_on_itself(self):
		agent = self.agent()
		self.thread(agent)
		out = self.tool("propose_routine", **SALES_ARGS)
		self.assertTrue(out["valid"], out)
		self.assertEqual(out["agent"], agent.name)
		by_id = self.tool("propose_routine", agent=agent.agent_id, **SALES_ARGS)
		self.assertEqual((by_id["valid"], by_id["agent"]), (True, agent.name))

	def test_agent_thread_cannot_save_a_routine_on_another_agent(self):
		agent, other = self.agent(), self.agent(agent_name="Other agent")
		conv = self.thread(agent)
		out = self.tool("propose_routine", agent=other.name, **SALES_ARGS)
		self.assertEqual(out["problems"], [OTHER_AGENT_SENTENCE])
		r, _card, _sealed, token = self.park_in(conv, "save_routine", {"agent": other.name, **SALES_ARGS})
		self.assertFalse(r["ok"], r)
		self.assertIn(OTHER_AGENT_SENTENCE, r["error"]["message"])
		self.assertIsNone(token)
		self.assertEqual(self.routines(), 0)

	def test_agent_thread_save_parks_the_full_card_and_saves_off_after_the_confirm(self):
		agent = self.agent()
		conv = self.thread(agent)
		r, card_, sealed, token = self.park_in(conv, "save_routine", SALES_ARGS)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertEqual((card_["kind"], card_["agent"], card_["enabled"]), ("routine", agent.name, False))
		self.assertEqual(len(card_["steps"]), 3)
		self.assertEqual(sealed["agent"], agent.name)
		self.assertEqual(self.routines(), 0)
		# The confirm runs from the browser, with no agent session.
		_agent_run_ctx.clear_session_key()
		with _as(OWNER):
			done = api.dispatch_confirmed("save_routine", sealed, allow_risky=True)
		self.assertTrue(done["ok"], done)
		row = frappe.db.get_value("Jarvis Routine", done["data"]["name"], "*", as_dict=True)
		self.assertEqual((row.agent, row.routine_owner, row.enabled), (agent.name, OWNER, 0))

	def test_save_without_the_card_is_impossible(self):
		agent = self.agent()
		conv = self.thread(agent)
		with self.assertRaises(PermissionDeniedError):
			self.tool("save_routine", **SALES_ARGS)
		frappe.db.set_value("Jarvis Conversation", conv, "auto_mode", 1)
		r, _card, _sealed, token = self.park_in(conv, "save_routine", SALES_ARGS)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		self.assertIsNotNone(token)
		self.assertEqual(self.routines(), 0)

	def test_agent_thread_cannot_call_save_agent(self):
		agent = self.agent()
		self.thread(agent)
		key = _agent_run_ctx.get_session_key()
		frappe.db.set_value(DOCTYPE, agent.name, "tools_json", '["propose_agent", "save_agent"]')
		for name in ("propose_agent", "save_agent"):
			self.assertIn("cannot build or change agents", user_agents.tool_refusal(key, OWNER, name))
			with self.assertRaises(PermissionDeniedError):
				self.tool(name, agent_name="Child")
		self.assertEqual(self.agents(), 1)

	def test_telegram_key_refused(self):
		# A linked person's own private Telegram chat may use the routine tools (owner,
		# 2026-12-02); an unlinked sender and an allowed-request grant key are still refused.
		agent = self.agent()
		key = TELEGRAM_KEY.format(agent.agent_id)
		grant_key = f"agent:{agent.agent_id}:tgroup:-100123:g-abcdefghij"
		with patch("jarvis.agents.channels.link_refusal", return_value=None):
			for name in ("propose_routine", "save_routine"):
				self.assertIsNone(user_agents.tool_refusal(key, OWNER, name), name)
				self.assertIsNotNone(user_agents.tool_refusal(grant_key, OWNER, name), name)
		_agent_run_ctx.set_session_key(key)
		for name in ("propose_routine", "save_routine"):
			with self.assertRaises(PermissionDeniedError):
				self.tool(name, agent=agent.name, **SALES_ARGS)

	def test_routine_run_refused(self):
		agent = self.agent()
		frappe.flags.in_agent_routine = True
		frappe.flags.agent_routine_agent = agent.name
		for name in ("propose_routine", "save_routine"):
			with self.assertRaises(PermissionDeniedError):
				self.tool(name, agent=agent.name, **SALES_ARGS)

	def test_shared_user_gets_a_routine_owned_by_them(self):
		agent = self.agent(visibility="Shared", access=[{"principal_type": "User", "principal": OTHER}])
		conv = self.thread(agent, user=OTHER)
		r, _card, sealed, _token = self.park_in(conv, "save_routine", SALES_ARGS, user=OTHER)
		self.assertEqual(r["data"]["status"], "pending_confirmation", r)
		_agent_run_ctx.clear_session_key()
		with _as(OTHER):
			done = api.dispatch_confirmed("save_routine", sealed, allow_risky=True)
		self.assertTrue(done["ok"], done)
		owner = frappe.db.get_value("Jarvis Routine", done["data"]["name"], "routine_owner")
		self.assertEqual(owner, OTHER)

	def test_a_mail_routine_from_a_standard_agents_thread_gets_the_plain_sentence(self):
		agent = self.agent(READ)
		self.thread(agent)
		out = self.tool("propose_routine", **SALES_ARGS)
		self.assertEqual(
			out["problems"],
			[user_agents.EMAIL_OFF + " " + app_step_guide.NO_MAIL],
		)

	def test_a_custom_agent_gets_the_routine_tools_from_the_switch(self):
		bare = self.make_agent(tools_json='["get_list"]', enabled=1)
		key = WEB_KEY.format(bare.agent_id)
		self.assertIsNone(user_agents.tool_refusal(key, OWNER, "save_routine"))
		frappe.db.set_value(DOCTYPE, bare.name, "routines_enabled", 0)
		self.assertEqual(user_agents.tool_refusal(key, OWNER, "save_routine"), user_agents.ROUTINES_OFF)
		listed = self.make_agent(
			tools_json='["get_list", "save_routine"]', enabled=1, agent_name="Listed", routines_enabled=0
		)
		self.assertEqual(
			user_agents.tool_refusal(WEB_KEY.format(listed.agent_id), OWNER, "save_routine"),
			user_agents.ROUTINES_OFF,
			"the switch decides, a pick of the tool does not",
		)


class TestAddOnLines(AbilityCase):
	def test_an_add_that_is_on_adds_its_line_and_one_that_is_off_adds_none(self):
		core = user_agents.level_tools(READ)
		change_line = "Create, update, delete, submit and cancel records, and run record actions"
		self.assertEqual(
			card.level_lines(READ, core),
			["Read records and run reports", change_line, "Asks you before it changes anything"],
		)
		lines = card.level_lines(READ, core + ["save_routine", "call_connector", "export_excel"])
		self.assertEqual(
			lines,
			[
				"Read records and run reports",
				change_line,
				"Add routines to itself in its own chat",
				"Use your connected apps",
				"Read uploaded files and make Excel and PDF files",
				"Asks you before it changes anything",
			],
		)

	def test_the_dto_shows_the_switches_and_update_agent_saves_them(self):
		dto = self.api(api_agents.create_agent, OWNER, "Switches")
		out = self.api(
			api_agents.update_agent, OWNER, dto["name"], files_enabled=0, routines_enabled=0, apps_enabled=0
		)
		# an old caller may still send files_enabled: accepted and ignored
		self.assertEqual(
			(out["routines_enabled"], out["apps_enabled"], out["files_enabled"]), (False, False, True)
		)
		self.assertIn("export_excel", out["tools"])
		self.assertNotIn("save_routine", out["tools"])
		self.assertIn("Read uploaded files and make Excel and PDF files", out["abilities"])
		row = frappe.db.get_value(
			DOCTYPE, dto["name"], ["files_enabled", "routines_enabled", "sync_status"], as_dict=True
		)
		self.assertEqual((row.files_enabled, row.routines_enabled, row.sync_status), (1, 0, "Pending"))
		self.assertTrue(user_agents.addon_on({"files_enabled": 0}, user_agents.ADDON_FILES))

	def test_the_patch_sets_files_enabled_on_old_rows_and_is_idempotent(self):
		agent = self.level_agent(READ)
		frappe.db.set_value(DOCTYPE, agent.name, "files_enabled", 0)
		v2_35_agents_files_always_on.execute()
		v2_35_agents_files_always_on.execute()
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "files_enabled"), 1)

	def test_a_new_agent_has_the_default_switches(self):
		agent = self.level_agent(READ)
		row = frappe.db.get_value(
			DOCTYPE, agent.name, ["routines_enabled", "apps_enabled", "files_enabled"], as_dict=True
		)
		# Amendments 34: a new agent has no app, so the server-kept apps flag is off.
		self.assertEqual((row.routines_enabled, row.apps_enabled, row.files_enabled), (1, 0, 1))

	def test_a_connector_change_sends_level_agents_back_to_pending(self):
		self.connector_with_flags()
		agent = self.level_agent(CHANGE, apps=[{"app_key": "afapps"}])
		custom = self.make_agent(agent_name="Picked", enabled=1)
		doc = frappe._dict(has_value_changed=lambda field: True)
		with patch.object(user_agent_sync, "request_sync") as sync:
			user_agent_sync.on_connector_changed(doc, "after_insert")
		sync.assert_called_once()
		self.assertEqual(frappe.db.get_value(DOCTYPE, agent.name, "sync_status"), "Pending")
		self.assertEqual(frappe.db.get_value(DOCTYPE, custom.name, "sync_status"), "Synced")
		with patch.object(user_agent_sync, "request_sync") as sync:
			user_agent_sync.on_connector_changed(
				frappe._dict(has_value_changed=lambda field: False), "on_update"
			)
		sync.assert_not_called()
