"""Run the usage backfill SQL against an isolated legacy-row fixture."""

import importlib.util
import json
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

JARVIS = Path(__file__).resolve().parents[1]
TABLE = "tabJarvis Turn Usage"


class TestUsageMigration(unittest.TestCase):
	def test_backfill_repairs_legacy_defaults_and_preserves_recorded_snapshots(self):
		with closing(sqlite3.connect(":memory:")) as database:
			database.execute(
				f"""CREATE TABLE `{TABLE}` (
					name TEXT PRIMARY KEY, user TEXT, profile_tier TEXT, profile_agent_id TEXT,
					reasoning_tokens INT, reasoning_reported INT, reasoning_included_in_output INT
				)"""
			)
			database.executemany(
				f"INSERT INTO `{TABLE}` VALUES (?, ?, ?, ?, ?, ?, ?)",
				[
					("included", "owner", "full", "", 4, 1, 1),
					("additional", "owner", "auxiliary", "aux:polish", 12, 1, 0),
					("default_aux", "owner", None, "aux:title", 0, 0, 1),
					("default_ownerless", None, "full", "", 0, 0, 1),
					("ownerless_aux", "", "auxiliary", "aux:wiki_lint", 0, 0, 1),
					("scope_only", "", None, "aux:lint", 0, 0, 1),
					("workspace", "", "auxiliary", "aux:wiki_lint", 15, 1, 0),
				],
			)

			doc = JARVIS / "jarvis/doctype/jarvis_turn_usage/jarvis_turn_usage.json"
			fields = {field["fieldname"]: field for field in json.loads(doc.read_text())["fields"]}
			self.assertNotIn("default", fields["usage_kind"])
			self.assertNotIn("default", fields["attribution_scope"])

			def has_column(doctype, column):
				self.assertEqual(doctype, "Jarvis Turn Usage")
				return column in {row[1] for row in database.execute(f"PRAGMA table_info(`{TABLE}`)")}

			def add_index(doctype, columns, *, index_name):
				self.assertEqual(doctype, "Jarvis Turn Usage")
				columns_sql = ", ".join(f'"{column}"' for column in columns)
				database.execute(f'CREATE INDEX IF NOT EXISTS "{index_name}" ON `{TABLE}` ({columns_sql})')

			def reload_doc(module, document_type, name):
				self.assertEqual((module, document_type, name), ("jarvis", "doctype", "jarvis_turn_usage"))
				for name, field in fields.items():
					if has_column("Jarvis Turn Usage", name):
						continue
					column_type = "INTEGER" if field["fieldtype"] in {"Check", "Int"} else "TEXT"
					default = field.get("default")
					if default is not None:
						literal = database.execute("SELECT quote(?)", (default,)).fetchone()[0]
						column_type += f" DEFAULT {literal}"
					database.execute(f'ALTER TABLE `{TABLE}` ADD COLUMN "{name}" {column_type}')
				controller.on_doctype_update()

			frappe = Mock()
			frappe.db.has_column.side_effect = has_column
			frappe.db.sql.side_effect = database.execute
			frappe.db.add_index.side_effect = add_index
			frappe.reload_doc.side_effect = reload_doc

			def load_patch(name):
				spec = importlib.util.spec_from_file_location(name, JARVIS / "patches" / f"{name}.py")
				module = importlib.util.module_from_spec(spec)
				with patch.dict(sys.modules, frappe=frappe):
					spec.loader.exec_module(module)
				return module

			controller_spec = importlib.util.spec_from_file_location("turn_usage", doc.with_suffix(".py"))
			controller = importlib.util.module_from_spec(controller_spec)
			with patch.dict(
				sys.modules,
				{
					"frappe": frappe,
					"frappe.model.document": SimpleNamespace(Document=type("Document", (), {})),
					"jarvis.permissions": SimpleNamespace(NotRenamable=type("NotRenamable", (), {})),
				},
			):
				controller_spec.loader.exec_module(controller)

			phase3 = load_patch("v2_38_reload_turn_usage_phase3")
			phase32 = load_patch("v2_39_reload_turn_usage_phase3_2")
			self.assertFalse(has_column("Jarvis Turn Usage", "usage_kind"))
			phase3.execute()
			database.execute(
				f"UPDATE `{TABLE}` SET attribution_scope = 'workspace' WHERE name = 'scope_only'"
			)
			database.execute(
				f"""UPDATE `{TABLE}` SET usage_kind = 'interactive', attribution_scope = 'user'
				WHERE name IN ('default_aux', 'default_ownerless')"""
			)
			database.execute(
				f"""UPDATE `{TABLE}`
				SET usage_kind = 'auxiliary_workspace', attribution_scope = 'workspace',
					auxiliary_feature = 'explicit', reasoning_inclusion_mode = 'mixed',
					additional_reasoning_tokens = 5, recorded_period_key = 'ALL'
				WHERE name = 'workspace'"""
			)
			expected = [
				("additional", "owner", "auxiliary_user", "user", "polish", 12, "additional", None),
				("default_aux", "owner", "auxiliary_user", "user", "title", 0, None, None),
				("default_ownerless", None, "unattributed", "unattributed", None, 0, None, None),
				("included", "owner", "interactive", "user", None, 0, "included", None),
				("ownerless_aux", "", "unattributed", "unattributed", "wiki_lint", 0, None, None),
				("scope_only", "", None, "workspace", "lint", 0, None, None),
				("workspace", "", "auxiliary_workspace", "workspace", "explicit", 5, "mixed", "ALL"),
			]
			for attempt in range(2):
				if attempt:
					phase3.execute()
				phase32.execute()
				rows = database.execute(
					f"""SELECT name, user, usage_kind, attribution_scope, auxiliary_feature,
						additional_reasoning_tokens, reasoning_inclusion_mode, recorded_period_key
					FROM `{TABLE}` ORDER BY name"""
				).fetchall()
				self.assertEqual(rows, expected)

			indexes = {
				row[1]: [column[2] for column in database.execute(f'PRAGMA index_info("{row[1]}")')]
				for row in database.execute(f"PRAGMA index_list(`{TABLE}`)")
				if row[3] == "c"
			}
			self.assertEqual(
				indexes,
				{
					"user_day_idx": ["user", "day"],
					"day_model_idx": ["day", "model"],
					"scope_day_idx": ["attribution_scope", "day"],
				},
			)

	def test_v2_40_backfill_only_unambiguous_auth_modes(self):
		with closing(sqlite3.connect(":memory:")) as database:
			database.execute(
				f"""CREATE TABLE `{TABLE}` (
					name TEXT PRIMARY KEY,
					recorded_provider TEXT,
					recorded_auth_mode TEXT,
					provider_cost_reported INT,
					provider_cost_usd REAL
				)"""
			)
			database.executemany(
				f"INSERT INTO `{TABLE}` VALUES (?, ?, ?, ?, ?)",
				[
					("or_reported", "openrouter", "", 1, 0.25),
					("ds_api", "deepseek", "", 0, None),
					("cli_sub", "anthropic_cli", "", 0, None),
					("codex_sub", "openai-codex", "", 0, None),
					("dual_openai", "openai", "", 0, None),
					("dual_anthropic", "anthropic", "", 0, None),
					("already_set", "openai", "subscription", 0, None),
				],
			)

			def has_column(doctype, column):
				return column in {row[1] for row in database.execute(f"PRAGMA table_info(`{TABLE}`)")}

			frappe = Mock()
			frappe.db.has_column.side_effect = has_column
			frappe.db.sql.side_effect = database.execute

			spec = importlib.util.spec_from_file_location(
				"v2_40_reload_turn_usage_auth_mode",
				JARVIS / "patches" / "v2_40_reload_turn_usage_auth_mode.py",
			)
			mod = importlib.util.module_from_spec(spec)
			with patch.dict(sys.modules, frappe=frappe):
				spec.loader.exec_module(mod)

			mod.execute()
			mod.execute()

			got = dict(database.execute(f"SELECT name, recorded_auth_mode FROM `{TABLE}`").fetchall())
			self.assertEqual(got["or_reported"], "api_key")
			self.assertEqual(got["ds_api"], "api_key")
			self.assertEqual(got["cli_sub"], "subscription")
			self.assertEqual(got["codex_sub"], "subscription")
			self.assertEqual(got["dual_openai"], "")
			self.assertEqual(got["dual_anthropic"], "")
			self.assertEqual(got["already_set"], "subscription")
