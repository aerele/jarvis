"""The Turn Usage backfill (``v2_38_turn_usage_attribution``), run on real rows."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.patches import v2_38_turn_usage_attribution as backfill

TURN_USAGE = "Jarvis Turn Usage"
KEY_PREFIX = "agent:usagemigration-"
COLUMNS = (
	"usage_kind",
	"attribution_scope",
	"auxiliary_feature",
	"additional_reasoning_tokens",
	"reasoning_inclusion_mode",
	"recorded_auth_mode",
)


class TestUsageMigration(FrappeTestCase):
	def setUp(self):
		self._clean()
		self.addCleanup(self._clean)

	def _clean(self):
		frappe.db.delete(TURN_USAGE, {"session_key": ["like", f"{KEY_PREFIX}%"]})
		frappe.db.commit()

	def _old_row(self, key: str, **values) -> None:
		"""A row as it looks right after the new columns are added: NULL, or the column default."""
		doc = frappe.get_doc(
			{
				"doctype": TURN_USAGE,
				"session_key": KEY_PREFIX + key,
				"day": "2026-11-01",
				"model": "m",
			}
		).insert(ignore_permissions=True)
		row = {**dict.fromkeys(COLUMNS), "additional_reasoning_tokens": 0, "user": "owner@example.test"}
		frappe.db.set_value(TURN_USAGE, doc.name, {**row, **values}, update_modified=False)

	def _migrate(self) -> dict:
		with patch.object(frappe, "reload_doc"), patch.object(frappe.db, "commit") as commit:
			backfill.execute()
		commit.assert_not_called()  # a failed batch must roll back the earlier ones
		rows = frappe.get_all(
			TURN_USAGE, {"session_key": ["like", f"{KEY_PREFIX}%"]}, ["session_key", *COLUMNS]
		)
		return {r.session_key.removeprefix(KEY_PREFIX): r for r in rows}

	def test_what_the_turn_was_for(self):
		self._old_row("chat")
		self._old_row("title", profile_agent_id="aux:title")
		self._old_row("bare", profile_agent_id="aux:")
		self._old_row("tier", profile_tier="auxiliary")
		self._old_row("ownerless", user=None, profile_agent_id="aux:wiki_lint")
		self._old_row(
			"workspace",
			user="",
			profile_agent_id="aux:wiki_lint",
			usage_kind="auxiliary_workspace",
			attribution_scope="workspace",
			auxiliary_feature="explicit",
		)
		rows = {
			key: (r.usage_kind, r.attribution_scope, r.auxiliary_feature or "")
			for key, r in self._migrate().items()
		}
		self.assertEqual(
			rows,
			{
				"chat": ("interactive", "user", ""),
				"title": ("auxiliary_user", "user", "title"),
				"bare": ("auxiliary_user", "user", ""),
				"tier": ("auxiliary_user", "user", ""),
				"ownerless": ("unattributed", "unattributed", "wiki_lint"),
				"workspace": ("auxiliary_workspace", "workspace", "explicit"),
			},
		)

	def test_reasoning_split(self):
		reported = {"reasoning_reported": 1, "reasoning_tokens": 12}
		self._old_row("inside", **reported, reasoning_included_in_output=1)
		self._old_row("on_top", **reported, reasoning_included_in_output=0)
		self._old_row("none", reasoning_included_in_output=1)
		self._old_row("recorded", **reported, reasoning_inclusion_mode="mixed", additional_reasoning_tokens=5)
		rows = {
			key: (r.additional_reasoning_tokens, r.reasoning_inclusion_mode or "")
			for key, r in self._migrate().items()
		}
		self.assertEqual(
			rows,
			{
				"inside": (0, "included"),
				"on_top": (12, "additional"),
				"none": (0, ""),
				"recorded": (5, "mixed"),
			},
		)

	def test_sign_in_type_stays_unknown_unless_the_row_proves_it(self):
		self._old_row(
			"charged", recorded_provider="openrouter", provider_cost_reported=1, provider_cost_usd=0.2
		)
		self._old_row("claude_cli", recorded_provider="anthropic_cli")
		self._old_row("codex", recorded_provider="OpenAI-Codex")
		self._old_row("recorded", recorded_provider="openai", recorded_auth_mode="subscription")
		for provider in ("deepseek", "openrouter", "google", "openai", "anthropic", ""):
			self._old_row(f"unknown_{provider}", recorded_provider=provider)
		rows = {key: r.recorded_auth_mode or "" for key, r in self._migrate().items()}
		self.assertEqual(rows.pop("charged"), "api_key")
		self.assertEqual({rows.pop(k) for k in ("claude_cli", "codex", "recorded")}, {"subscription"})
		self.assertEqual(set(rows.values()), {""})
		self.assertEqual(len(rows), 6)

	def test_every_batch_is_filled_and_a_second_run_changes_nothing(self):
		for i in range(7):
			self._old_row(f"row{i}", profile_agent_id="aux:title")
		with patch.object(backfill, "BATCH", 3):
			first = self._migrate()
			second = self._migrate()
		self.assertEqual({r.usage_kind for r in first.values()}, {"auxiliary_user"})
		self.assertEqual(len(first), 7)
		self.assertEqual(first, second)
