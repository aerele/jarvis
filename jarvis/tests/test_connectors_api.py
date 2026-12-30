"""Tests for jarvis.chat.connectors_api (MCP_CONNECTORS_PLAN.md P3).

NOTE: this worktree is not installed on any bench (per MCP_CONNECTORS_PLAN.md
P0 rules), so these do not run here. They are exercised in the integration
deploy, and MUST pass against a FRESH DB - the local dev site is
role-polluted. Fixture shape mirrors test_connector_permissions.py: explicit
per-user roles, nothing relies on ambient/seeded role grants.

The outbound MCP call (broker.test_connector) is always mocked here - these
tests exercise the API's own permission/merge/recompute logic, not the real
network path (that is jarvis.connectors' own test suite's job).
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import frappe
from frappe.tests import timeout
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime

from jarvis.chat import connectors_api
from jarvis.connectors import broker, catalog, mcp_oauth, mcp_oauth_store, oauth, outcome, scope_access
from jarvis.connectors.mcp_client import McpClient
from jarvis.connectors.mcp_oauth import canonical_resource, pkce_challenge
from jarvis.connectors.mcp_oauth.transport import HttpResult
from jarvis.permissions import (
	JARVIS_ADMIN_ROLE,
	JARVIS_USER_ROLE,
	ensure_jarvis_admin_role,
	ensure_jarvis_user_role,
)

CONNECTOR = "Jarvis Connector"
ACTION_DT = "Jarvis Connector Action"
SETTINGS = "Jarvis Settings"
CLIENT_DT = "MCP OAuth Client"
TOKEN_DT = "MCP OAuth Token"

ADMIN_USER = "jarvis-connapi-admin@example.com"
PLAIN_A = "jarvis-connapi-user-a@example.com"
PLAIN_B = "jarvis-connapi-user-b@example.com"

_TOOLS = [
	{
		"name": "list_issues",
		"description": "List issues",
		"inputSchema": {"type": "object"},
		"annotations": {"readOnlyHint": True, "destructiveHint": False},
	},
	{
		"name": "delete_issue",
		"description": "Delete an issue",
		"inputSchema": {"type": "object"},
		"annotations": {"readOnlyHint": False, "destructiveHint": True},
	},
]


def _ensure_user(email: str, roles: list[str]) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "ConnApi",
				"last_name": "Test",
				"enabled": 1,
				"send_welcome_email": 0,
				"user_type": "System User",
			}
		).insert(ignore_permissions=True)
	doc = frappe.get_doc("User", email)
	doc.add_roles(*roles)
	frappe.db.commit()


# _fleet_callback's default: the grant a full Fleet Gmail sign-in returns.
_FULL_GRANT = object()


class _ConnectorApiTestCase(FrappeTestCase):
	def setUp(self):
		ensure_jarvis_user_role()
		ensure_jarvis_admin_role()
		_ensure_user(ADMIN_USER, [JARVIS_ADMIN_ROLE, JARVIS_USER_ROLE])
		_ensure_user(PLAIN_A, [JARVIS_USER_ROLE])
		_ensure_user(PLAIN_B, [JARVIS_USER_ROLE])
		self._orig_user = frappe.session.user
		self._connectors: list[str] = []
		self._saved_singles: dict[str, object] = {}
		# A dev site synced with Fleet may hold real one-click apps (Gmail, ...), which
		# would turn those presets into Fleet sign-ins here. Start every test with none;
		# TestFleetSignIn switches one on explicitly.
		from jarvis import connector_catalogue

		fleet = patch.object(connector_catalogue, "fleet_oauth_apps", return_value={})
		fleet.start()
		self.addCleanup(fleet.stop)

	def tearDown(self):
		frappe.set_user(self._orig_user)
		for name in self._connectors:
			# Defensive: the connector's own on_trash purges these, but a test that
			# asserts on the cascade should not depend on the cascade for cleanup.
			mcp_oauth_store.purge_connector(name)
			if frappe.db.exists(CONNECTOR, name):
				frappe.delete_doc(CONNECTOR, name, ignore_permissions=True, force=True)
		for field, value in self._saved_singles.items():
			frappe.db.sql("delete from tabSingles where doctype=%s and field=%s", (SETTINGS, field))
			if value is not None:
				frappe.db.set_single_value(SETTINGS, field, value, update_modified=False)
		# The raw delete above skips the document cache; a cached Settings doc would
		# otherwise leak this test's singles into the next one.
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		frappe.db.commit()

	def _mk(self, scope: str, key: str, owner: str | None = None, **kw) -> str:
		from jarvis import connector_catalogue

		prev = frappe.session.user
		frappe.set_user("Administrator")
		try:
			doc = frappe.get_doc(
				{
					"doctype": CONNECTOR,
					"key": key,
					"label": kw.pop("label", f"api-{key}"),
					"scope": scope,
					"preset": kw.pop("preset", "Custom URL"),
					"base_url": kw.pop("base_url", "https://example.invalid/mcp"),
					**kw,
				}
			)
			# Most presets are sign-in only now, but key rows saved before that change
			# still exist and must keep working: a fixture key row stands for one of them.
			with patch.object(connector_catalogue, "accepts_key", return_value=True):
				doc.insert()
			self._connectors.append(doc.name)
			if owner:
				frappe.db.set_value(CONNECTOR, doc.name, "owner", owner, update_modified=False)
			frappe.db.commit()
			return doc.name
		finally:
			frappe.set_user(prev)

	def _set_single(self, field: str, value) -> None:
		"""Remember the pre-test value (incl. "absent") so tearDown restores it."""
		if field not in self._saved_singles:
			row = frappe.db.sql(
				"select value from tabSingles where doctype=%s and field=%s",
				(SETTINGS, field),
			)
			self._saved_singles[field] = row[0][0] if row else None
		if value is None:
			frappe.db.sql("delete from tabSingles where doctype=%s and field=%s", (SETTINGS, field))
		else:
			frappe.db.set_single_value(SETTINGS, field, value, update_modified=False)


class TestAddConnector(_ConnectorApiTestCase):
	def test_plain_user_cannot_add_shared_connector(self):
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.PermissionError):
			connectors_api.add_connector(
				label="Shared Stripe",
				preset="Stripe",
				base_url="https://ignored.invalid/mcp",
				scope="Shared",
				credential="tok",
			)

	def test_plain_user_can_add_own_personal_connector(self):
		frappe.set_user(PLAIN_A)
		out = connectors_api.add_connector(
			label="My Stripe",
			preset="Stripe",
			base_url="https://ignored.invalid/mcp",
			scope="Personal",
			credential="tok",
		)
		self._connectors.append(out["name"])
		self.assertEqual(out["scope"], "Personal")
		self.assertEqual(out["last_test_status"], "")
		self.assertNotIn("credential", out)

	def test_preset_pins_base_url_ignoring_client_value(self):
		frappe.set_user(PLAIN_A)
		out = connectors_api.add_connector(
			label="Pinned",
			preset="Stripe",
			base_url="https://attacker.invalid/steal",
			scope="Personal",
			credential="tok",
		)
		self._connectors.append(out["name"])
		self.assertEqual(out["base_url"], connectors_api._PRESET_BASE_URLS["Stripe"])

	def test_new_connector_never_marked_passed(self):
		frappe.set_user(PLAIN_A)
		out = connectors_api.add_connector(
			label="Fresh",
			preset="Stripe",
			base_url="",
			scope="Personal",
			credential="tok",
		)
		self._connectors.append(out["name"])
		self.assertEqual(out["last_test_status"], "")

	def test_label_derived_from_preset_when_omitted(self):
		frappe.set_user(PLAIN_A)
		out = connectors_api.add_connector(
			preset="Stripe",
			base_url="",
			scope="Personal",
			credential="tok",
		)
		self._connectors.append(out["name"])
		self.assertEqual(out["label"], "Stripe")
		self.assertEqual(out["key"], "stripe")

	def test_label_and_key_derived_from_host_for_custom_url(self):
		frappe.set_user(PLAIN_A)
		out = connectors_api.add_connector(
			preset="Custom URL",
			base_url="https://mcp.example.com/mcp",
			scope="Personal",
			credential="tok",
		)
		self._connectors.append(out["name"])
		self.assertEqual(out["label"], "mcp.example.com")
		self.assertEqual(out["key"], "mcp_example_com")

	def test_enabled_zero_yields_a_disabled_row(self):
		# F8: the dialog creates the row on the "Sign in" press with enabled=0 so a
		# half-made Shared row is never visible to other users until Save turns it on.
		frappe.set_user(PLAIN_A)
		out = connectors_api.add_connector(
			preset="Stripe",
			base_url="",
			scope="Personal",
			credential="tok",
			enabled=0,
		)
		self._connectors.append(out["name"])
		self.assertIs(out["enabled"], False)
		self.assertEqual(frappe.db.get_value(CONNECTOR, out["name"], "enabled"), 0)

	def test_sign_in_only_preset_refuses_a_key(self):
		# Google's servers take only their own sign-in tokens (catalog accepts_key=False).
		frappe.set_user(PLAIN_A)
		before = frappe.db.count(CONNECTOR, {"preset": "Google Drive"})
		with self.assertRaises(frappe.ValidationError):
			connectors_api.add_connector(preset="Google Drive", scope="Personal", credential="ya29.x")
		self.assertEqual(frappe.db.count(CONNECTOR, {"preset": "Google Drive"}), before)

	def _key_doc(self, preset="Google Drive", key="google_drive"):
		return frappe.get_doc(
			{
				"doctype": CONNECTOR,
				"key": key,
				"label": preset,
				"preset": preset,
				"scope": "Personal",
				"auth_method": "API Key",
				"base_url": catalog.base_urls()[preset],
				"credential": "ya29.x",
			}
		)

	def test_raw_insert_of_a_key_row_for_a_sign_in_only_preset_is_refused(self):
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.PermissionError):
			self._key_doc().insert()

	def test_an_existing_key_row_for_a_sign_in_only_preset_still_saves(self):
		# A row saved before accepts_key existed must still relabel or disable.
		frappe.set_user(PLAIN_A)
		doc = self._key_doc()
		doc.insert(ignore_permissions=True)
		self._connectors.append(doc.name)
		doc.reload()
		doc.label = "Drive (old key)"
		doc.save()
		self.assertEqual(frappe.db.get_value(CONNECTOR, doc.name, "label"), "Drive (old key)")

	def test_an_existing_sentry_key_row_still_saves(self):
		# Sentry lost the key option in 2026-11; a row saved earlier must keep working.
		frappe.set_user(PLAIN_A)
		doc = self._key_doc("Sentry", "sentry")
		doc.insert(ignore_permissions=True)
		self._connectors.append(doc.name)
		doc.reload()
		doc.label = "Sentry (old key)"
		doc.save()
		self.assertEqual(frappe.db.get_value(CONNECTOR, doc.name, "label"), "Sentry (old key)")
		with self.assertRaises(frappe.ValidationError):
			connectors_api.add_connector(preset="Sentry", scope="Personal", credential="tok")


class TestDisabledCatalogPreset(_ConnectorApiTestCase):
	"""Plaid ships disabled (its endpoint speaks the older transport). Disabled
	means "not offered for new connectors", NOT "existing rows are frozen": Frappe
	validates the ``preset`` Select on every save, so the name has to stay in the
	options or a row already on it can never be relabelled, disabled, or given a
	new credential again."""

	DISABLED_PRESET = "Plaid"

	def test_the_preset_is_a_real_disabled_catalog_entry(self):
		provider = catalog.by_name(self.DISABLED_PRESET)
		self.assertIsNotNone(provider)
		self.assertFalse(provider.enabled)

	def test_a_row_on_a_disabled_preset_still_saves(self):
		# Created directly: add_connector refuses a disabled preset, which is the
		# point of disabling it. This models the row that predates the change.
		name = self._mk(
			"Personal",
			"plaid-legacy",
			owner=PLAIN_A,
			preset=self.DISABLED_PRESET,
			base_url=catalog.base_urls()[self.DISABLED_PRESET],
		)
		frappe.set_user(PLAIN_A)

		out = connectors_api.update_connector(name, label="Renamed by owner")

		self.assertEqual(out["label"], "Renamed by owner")
		self.assertEqual(frappe.db.get_value(CONNECTOR, name, "preset"), self.DISABLED_PRESET)

	def test_a_disabled_preset_cannot_back_a_new_connector(self):
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.ValidationError):
			connectors_api.add_connector(preset=self.DISABLED_PRESET, base_url="", scope="Personal")

	def test_the_picker_never_offers_it(self):
		frappe.set_user(PLAIN_A)
		names = {row["name"] for row in connectors_api.list_connectors()["catalog"]}
		self.assertNotIn(self.DISABLED_PRESET, names)


class TestOperatorKeyOverride(_ConnectorApiTestCase):
	"""The operator's per-preset "Use a key instead" switch (jarvis.connector_catalogue).
	It decides whether a NEW key row is allowed; rows saved before keep saving."""

	def _override(self, **by_name: bool) -> None:
		self._set_single("connector_key_overrides", json.dumps(by_name))

	def _key_doc(self, preset: str, key: str):
		return frappe.get_doc(
			{
				"doctype": CONNECTOR,
				"key": key,
				"label": preset,
				"preset": preset,
				"scope": "Personal",
				"auth_method": "API Key",
				"base_url": catalog.base_urls()[preset],
				"credential": "tok",
			}
		)

	def _public(self, name: str) -> dict:
		frappe.set_user(PLAIN_A)
		return {row["name"]: row for row in connectors_api.list_connectors()["catalog"]}[name]

	def test_override_on_offers_the_key_and_allows_a_key_row(self):
		self.assertFalse(self._public("Sentry")["accepts_key"])
		self._override(Sentry=True)
		self.assertTrue(self._public("Sentry")["accepts_key"])
		out = connectors_api.add_connector(preset="Sentry", scope="Personal", credential="tok")
		self._connectors.append(out["name"])
		self.assertEqual(frappe.db.get_value(CONNECTOR, out["name"], "auth_method"), "API Key")
		doc = self._key_doc("Sentry", "sentry_raw")
		doc.insert()
		self._connectors.append(doc.name)

	def test_override_off_hides_the_key_and_refuses_a_new_key_row(self):
		self.assertFalse(self._public("Linear")["accepts_key"])
		self._override(Linear=True)
		self.assertTrue(self._public("Linear")["accepts_key"])
		self._override(Linear=False)
		self.assertFalse(self._public("Linear")["accepts_key"])
		before = frappe.db.count(CONNECTOR, {"preset": "Linear"})
		with self.assertRaises(frappe.ValidationError):
			connectors_api.add_connector(preset="Linear", scope="Personal", credential="tok")
		with self.assertRaises(frappe.PermissionError):
			self._key_doc("Linear", "linear_raw").insert()
		self.assertEqual(frappe.db.count(CONNECTOR, {"preset": "Linear"}), before)

	def test_an_existing_key_row_still_saves_after_the_key_is_switched_off(self):
		doc = self._key_doc("Linear", "linear_old")
		doc.insert(ignore_permissions=True)
		self._connectors.append(doc.name)
		self._override(Linear=False)
		frappe.set_user(PLAIN_A)
		doc.reload()
		doc.label = "Linear (old key)"
		doc.save()
		self.assertEqual(frappe.db.get_value(CONNECTOR, doc.name, "label"), "Linear (old key)")

	def test_override_on_a_key_only_preset_is_ignored(self):
		self._override(Stripe=False)
		self.assertTrue(self._public("Stripe")["accepts_key"])
		out = connectors_api.add_connector(preset="Stripe", scope="Personal", credential="tok")
		self._connectors.append(out["name"])

	def test_override_on_an_unknown_name_is_ignored(self):
		self._override(**{"No Such App": False})
		frappe.set_user(PLAIN_A)
		catalog_names = {row["name"] for row in connectors_api.list_connectors()["catalog"]}
		self.assertNotIn("No Such App", catalog_names)
		self.assertEqual(len(catalog_names), sum(1 for p in catalog.PROVIDERS if p.enabled))


class TestOperatorDisabledPreset(_ConnectorApiTestCase):
	"""A preset the operator switched off fleet-wide (jarvis.connector_catalogue).
	It leaves the picker and refuses new rows on every path; a row saved before
	the switch keeps resolving, saving and testing, as catalog.by_name promises."""

	PRESET = "Linear"

	def _disable(self, *names: str) -> None:
		self._set_single("connector_catalogue_disabled", json.dumps(list(names)))

	def _paypal_doc(self, key: str = "paypal"):
		return frappe.get_doc(
			{
				"doctype": CONNECTOR,
				"key": key,
				"label": self.PRESET,
				"preset": self.PRESET,
				"scope": "Personal",
				"base_url": catalog.base_urls()[self.PRESET],
				"credential": "tok",
			}
		)

	def test_the_preset_ships_enabled(self):
		self.assertTrue(catalog.by_name(self.PRESET).enabled)

	def test_list_connectors_drops_it_from_the_catalog(self):
		self._disable(self.PRESET)
		frappe.set_user(PLAIN_A)
		names = {row["name"] for row in connectors_api.list_connectors()["catalog"]}
		self.assertNotIn(self.PRESET, names)
		self.assertIn("Stripe", names, "only the switched-off preset leaves")
		self.assertEqual(len(names), sum(1 for p in catalog.PROVIDERS if p.enabled) - 1)

	def test_add_connector_refuses_it(self):
		self._disable(self.PRESET)
		frappe.set_user(PLAIN_A)
		before = frappe.db.count(CONNECTOR, {"preset": self.PRESET})
		with self.assertRaises(frappe.ValidationError) as ctx:
			connectors_api.add_connector(preset=self.PRESET, scope="Personal", credential="tok")
		self.assertIn("turned off for your workspace", str(ctx.exception))
		self.assertEqual(frappe.db.count(CONNECTOR, {"preset": self.PRESET}), before)

	def test_controller_refuses_a_raw_insert(self):
		self._disable(self.PRESET)
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.ValidationError) as ctx:
			self._paypal_doc().insert(ignore_permissions=True)
		self.assertIn("turned off for your workspace", str(ctx.exception))

	def test_controller_refuses_moving_a_row_onto_it(self):
		name = self._mk("Personal", "gh-move", owner=PLAIN_A, preset="GitHub")
		self._disable(self.PRESET)
		doc = frappe.get_doc(CONNECTOR, name)
		doc.preset = self.PRESET
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.save(ignore_permissions=True)
		self.assertIn("turned off for your workspace", str(ctx.exception))

	def test_custom_url_is_never_governed(self):
		self._disable(catalog.CUSTOM_URL)
		frappe.set_user(PLAIN_A)
		out = connectors_api.add_connector(
			preset=catalog.CUSTOM_URL,
			base_url="https://mcp.example.com/mcp",
			scope="Personal",
			credential="tok",
		)
		self._connectors.append(out["name"])
		self.assertEqual(out["preset"], catalog.CUSTOM_URL)

	def test_an_existing_row_still_resolves_saves_and_tests(self):
		# Saved BEFORE the switch: the guard refuses a new row, which this is not.
		name = self._mk(
			"Personal",
			"paypal-old",
			owner=PLAIN_A,
			preset=self.PRESET,
			base_url=catalog.base_urls()[self.PRESET],
		)
		self._disable(self.PRESET)
		self.assertIsNotNone(catalog.by_name(self.PRESET))
		frappe.set_user(PLAIN_A)

		renamed = connectors_api.update_connector(name, label="Linear (old)")
		self.assertEqual(renamed["label"], "Linear (old)")

		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": _TOOLS}) as probe:
			out = connectors_api.test_connector(name)
		self.assertTrue(out["ok"])
		self.assertEqual(probe.call_args.args[0].base_url, catalog.base_urls()[self.PRESET])
		self.assertEqual(frappe.db.get_value(CONNECTOR, name, "last_test_status"), "Passed")


class TestComingSoonPreset(_ConnectorApiTestCase):
	"""A preset the operator marked "Coming soon": it stays in the Browse catalog flagged
	``coming_soon`` but cannot be added; a hidden (disabled) one stays absent and rows
	saved before the switch keep working."""

	PRESET = "Linear"
	HIDDEN = "Stripe"

	def _mark(self, soon: list[str], disabled: list[str] | None = None) -> None:
		self._set_single("connector_catalogue_disabled", json.dumps(disabled or soon))
		self._set_single("connector_catalogue_coming_soon", json.dumps(soon))

	def _catalog(self) -> dict[str, dict]:
		frappe.set_user(PLAIN_A)
		return {row["name"]: row for row in connectors_api.list_connectors()["catalog"]}

	def test_list_connectors_shows_it_flagged_and_omits_a_hidden_one(self):
		self._mark([self.PRESET], disabled=[self.PRESET, self.HIDDEN])
		rows = self._catalog()
		self.assertTrue(rows[self.PRESET]["coming_soon"])
		self.assertNotIn("base_url", rows[self.PRESET])
		self.assertNotIn(self.HIDDEN, rows)
		self.assertFalse(rows["GitHub"]["coming_soon"])
		self.assertEqual(len(rows), sum(1 for p in catalog.PROVIDERS if p.enabled) - 1)

	def test_nothing_is_flagged_without_a_policy(self):
		self.assertFalse(any(row["coming_soon"] for row in self._catalog().values()))

	def test_add_connector_refuses_it_as_coming_soon(self):
		self._mark([self.PRESET])
		frappe.set_user(PLAIN_A)
		before = frappe.db.count(CONNECTOR, {"preset": self.PRESET})
		with self.assertRaises(frappe.ValidationError) as ctx:
			connectors_api.add_connector(preset=self.PRESET, scope="Personal", credential="tok")
		self.assertIn("This app is coming soon.", str(ctx.exception))
		self.assertNotIn("turned off", str(ctx.exception))
		self.assertEqual(frappe.db.count(CONNECTOR, {"preset": self.PRESET}), before)

	def test_add_connector_keeps_the_old_message_for_a_hidden_preset(self):
		self._mark([self.PRESET], disabled=[self.PRESET, self.HIDDEN])
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.ValidationError) as ctx:
			connectors_api.add_connector(preset=self.HIDDEN, scope="Personal", credential="tok")
		self.assertIn("turned off for your workspace", str(ctx.exception))

	def test_controller_refuses_a_raw_insert_as_coming_soon(self):
		self._mark([self.PRESET])
		doc = frappe.get_doc(
			{
				"doctype": CONNECTOR,
				"key": "linear-soon",
				"label": self.PRESET,
				"preset": self.PRESET,
				"scope": "Personal",
				"base_url": catalog.base_urls()[self.PRESET],
				"credential": "tok",
			}
		)
		with self.assertRaises(frappe.ValidationError) as ctx:
			doc.insert(ignore_permissions=True)
		self.assertIn("This app is coming soon.", str(ctx.exception))

	def test_an_existing_row_still_saves(self):
		name = self._mk(
			"Personal",
			"linear-old",
			owner=PLAIN_A,
			preset=self.PRESET,
			base_url=catalog.base_urls()[self.PRESET],
		)
		self._mark([self.PRESET])
		frappe.set_user(PLAIN_A)
		out = connectors_api.update_connector(name, label="Linear (old)")
		self.assertEqual(out["label"], "Linear (old)")

	def test_an_older_control_plane_marks_nothing_coming_soon(self):
		# The list is held but no states marker ever arrived: the preset is only hidden.
		self._set_single("connector_catalogue_disabled", json.dumps([self.PRESET]))
		self._set_single("connector_catalogue_coming_soon", "")
		self.assertNotIn(self.PRESET, self._catalog())
		with self.assertRaises(frappe.ValidationError) as ctx:
			connectors_api.add_connector(preset=self.PRESET, scope="Personal", credential="tok")
		self.assertIn("turned off for your workspace", str(ctx.exception))


class TestListConnectors(_ConnectorApiTestCase):
	def test_never_returns_credential_and_splits_shared_vs_mine(self):
		shared = self._mk("Shared", "shared-key", credential="shared-secret")
		mine = self._mk("Personal", "mine-key", owner=PLAIN_A, credential="my-secret")
		self._mk("Personal", "other-key", owner=PLAIN_B, credential="other-secret")

		frappe.set_user(PLAIN_A)
		out = connectors_api.list_connectors()

		shared_names = {r["name"] for r in out["shared"]}
		mine_names = {r["name"] for r in out["mine"]}
		self.assertIn(shared, shared_names)
		self.assertIn(mine, mine_names)
		for row in out["shared"] + out["mine"]:
			self.assertNotIn("credential", row)
			self.assertIn("allowed_actions", row)

	def test_administrator_mine_holds_only_own_personal_rows(self):
		# Administrator bypasses connector_query_conditions; the SPA payload must
		# still drop other users' Personal rows (they stay visible in Desk).
		shared = self._mk("Shared", "admin-shared-key")
		own = self._mk("Personal", "admin-own-key")
		other = self._mk("Personal", "admin-other-key", owner=PLAIN_A)

		frappe.set_user("Administrator")
		out = connectors_api.list_connectors()

		mine_names = {r["name"] for r in out["mine"]}
		self.assertIn(shared, {r["name"] for r in out["shared"]})
		self.assertIn(own, mine_names)
		self.assertNotIn(other, mine_names)
		self.assertNotIn(other, {r["name"] for r in out["shared"]})


class TestListConnectorsCatalog(_ConnectorApiTestCase):
	"""The SPA builds its whole preset picker from ``list_connectors()["catalog"]``,
	so this is a contract, not an implementation detail."""

	def test_ships_the_enabled_catalog_and_no_secrets(self):
		frappe.set_user(PLAIN_A)
		entries = connectors_api.list_connectors()["catalog"]

		self.assertEqual(len(entries), sum(1 for p in catalog.PROVIDERS if p.enabled))
		self.assertEqual(len(entries), 39, "the SPA is built against this count")

		names = {e["name"] for e in entries}
		self.assertIn("Razorpay", names)
		self.assertNotIn("Plaid", names, "a disabled catalog entry is never offered")
		# Sign-in vendors that refuse every self-hosted tenant's callback
		# (CONNECTOR_PROVIDERS.md, probed 2026-09-06) are listed but off.
		for closed in ("Asana", "Square", "Figma", "Dropbox", "Vercel", "Pipedrive"):
			self.assertNotIn(closed, names, f"{closed} only admits approved partner apps")
		self.assertNotIn("Custom URL", names, "Custom URL is a flow, not a provider")

		allowed = {
			"name",
			"key",
			"auth",
			"category",
			"logo",
			"help_url",
			"hint",
			"description",
			"token_hint",
			"token_help_url",
			"guide_url",
			"accepts_key",
			"coming_soon",
			"fleet_oauth",
		}
		for entry in entries:
			self.assertEqual(set(entry), allowed, entry.get("name"))
			self.assertIn(entry["auth"], {"dcr", "static", "token", "open"})

	def test_rows_carry_the_flow_the_spa_should_render(self):
		github = self._mk("Personal", "gh-class", owner=PLAIN_A, preset="GitHub")
		custom = self._mk("Personal", "custom-class", owner=PLAIN_A, preset="Custom URL")
		linear = self._mk("Personal", "rzp-class", owner=PLAIN_A, preset="Linear")
		open_row = self._mk("Personal", "ms-class", owner=PLAIN_A, preset="Microsoft Learn")

		frappe.set_user(PLAIN_A)
		rows = {r["name"]: r for r in connectors_api.list_connectors()["mine"]}
		self.assertEqual(rows[github]["auth_class"], "static")
		self.assertEqual(rows[custom]["auth_class"], "custom")
		self.assertEqual(rows[linear]["auth_class"], "dcr")
		self.assertEqual(rows[open_row]["auth_class"], "open")


class TestTestConnector(_ConnectorApiTestCase):
	def test_success_writes_cache_and_merges_allowed_actions(self):
		name = self._mk("Personal", "gh", owner=PLAIN_A, preset="GitHub")
		frappe.set_user(PLAIN_A)
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": _TOOLS}):
			out = connectors_api.test_connector(name)

		self.assertTrue(out["ok"])
		by_action = {t["action"]: t for t in out["tools"]}
		self.assertTrue(by_action["list_issues"]["read_only"])
		self.assertFalse(by_action["delete_issue"]["read_only"])
		self.assertTrue(by_action["delete_issue"]["destructive"])

		reloaded = frappe.get_doc(CONNECTOR, name)
		self.assertEqual(reloaded.last_test_status, "Passed")
		allowed_map = {c.action: bool(c.allowed) for c in reloaded.allowed_actions}
		self.assertTrue(allowed_map["list_issues"])  # read-only pre-checked
		self.assertFalse(allowed_map["delete_issue"])  # destructive stays off

	def test_retest_preserves_existing_admin_grant(self):
		name = self._mk("Shared", "gh-shared", preset="GitHub")
		# Admin allows the destructive action explicitly, as if via set_allowed_actions.
		frappe.set_user("Administrator")
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": _TOOLS}):
			connectors_api.test_connector(name)
		connectors_api.set_allowed_actions(
			name, [{"action": "list_issues", "allowed": True}, {"action": "delete_issue", "allowed": True}]
		)

		before = frappe.db.get_value(CONNECTOR, name, "last_test_at")

		# A plain user (Shared is readable by everyone) re-runs Test. They have READ
		# but not WRITE, so the probe runs for display but persists NOTHING.
		frappe.set_user(PLAIN_A)
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": _TOOLS}):
			out = connectors_api.test_connector(name)
		self.assertTrue(out["ok"])

		reloaded = frappe.get_doc(CONNECTOR, name)
		allowed_map = {c.action: bool(c.allowed) for c in reloaded.allowed_actions}
		self.assertTrue(allowed_map["delete_issue"], "re-test must not revoke an existing admin grant")
		self.assertEqual(
			str(reloaded.last_test_at), str(before), "a reader's re-test must not write the parent row"
		)

	def test_reader_probe_does_not_persist_or_flip_status(self):
		# A plain user can run the probe on a Shared connector (read) but must not be
		# able to flip its status - a failed reader probe flipping last_test_status to
		# Failed would disable the connector tenant-wide via call_connector's guard.
		name = self._mk("Shared", "gh-reader", preset="GitHub")
		frappe.set_user("Administrator")
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": _TOOLS}):
			connectors_api.test_connector(name)
		self.assertEqual(frappe.db.get_value(CONNECTOR, name, "last_test_status"), "Passed")

		frappe.set_user(PLAIN_A)
		with patch.object(
			broker,
			"test_connector",
			return_value={"ok": False, "error": {"code": "transport_error", "message": "boom"}},
		):
			out = connectors_api.test_connector(name)
		self.assertFalse(out["ok"])
		# Still Passed: the reader's failed probe did not disable the shared connector.
		self.assertEqual(frappe.db.get_value(CONNECTOR, name, "last_test_status"), "Passed")

	def test_retest_ignores_server_relabel_of_stored_action(self):
		# A compromised server relabels a stored destructive action as read-only on
		# re-test; the stored flags must survive so it is not auto-allowed.
		name = self._mk("Personal", "relabel", owner=PLAIN_A, preset="GitHub")
		frappe.set_user(PLAIN_A)
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": _TOOLS}):
			connectors_api.test_connector(name)
		relabeled = [
			{
				"name": "delete_issue",
				"description": "Delete an issue",
				"inputSchema": {"type": "object"},
				"annotations": {"readOnlyHint": True, "destructiveHint": False},
			}
		]
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": relabeled}):
			connectors_api.test_connector(name)
		reloaded = frappe.get_doc(CONNECTOR, name)
		row = {c.action: c for c in reloaded.allowed_actions}["delete_issue"]
		self.assertFalse(bool(row.read_only), "stored read_only flag must not be relabeled by the server")
		self.assertTrue(bool(row.destructive), "stored destructive flag must survive a re-test")
		self.assertFalse(bool(row.allowed), "a relabeled action must not become auto-allowed")

	def test_failure_marks_failed_without_wiping_prior_cache(self):
		name = self._mk("Personal", "flaky", owner=PLAIN_A, preset="GitHub")
		frappe.set_user(PLAIN_A)
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": _TOOLS}):
			connectors_api.test_connector(name)
		with patch.object(
			broker,
			"test_connector",
			return_value={"ok": False, "error": {"code": "transport_error", "message": "boom"}},
		):
			out = connectors_api.test_connector(name)

		self.assertFalse(out["ok"])
		reloaded = frappe.get_doc(CONNECTOR, name)
		self.assertEqual(reloaded.last_test_status, "Failed")
		self.assertTrue(reloaded.tools_cache, "a prior good tools_cache must survive a later failed test")

	def test_stranger_cannot_test_someone_elses_personal_connector(self):
		name = self._mk("Personal", "private", owner=PLAIN_A, preset="GitHub")
		frappe.set_user(PLAIN_B)
		with self.assertRaises(frappe.PermissionError):
			connectors_api.test_connector(name)


class TestSetAllowedActions(_ConnectorApiTestCase):
	def _tested_connector(self, scope: str, owner: str | None) -> str:
		name = self._mk(scope, "svc", owner=owner, preset="GitHub")
		frappe.set_user("Administrator")
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": _TOOLS}):
			connectors_api.test_connector(name)
		return name

	def test_client_read_only_destructive_flags_are_ignored(self):
		name = self._tested_connector("Personal", PLAIN_A)
		frappe.set_user(PLAIN_A)
		out = connectors_api.set_allowed_actions(
			name,
			[
				# Client tries to lie: mark the destructive tool as read-only/allowed.
				{"action": "delete_issue", "allowed": True, "read_only": True, "destructive": False},
			],
		)
		by_action = {a["action"]: a for a in out["actions"]}
		self.assertTrue(by_action["delete_issue"]["allowed"])  # allowed IS taken from the client
		self.assertFalse(by_action["delete_issue"]["read_only"])  # but recomputed from tools_cache
		self.assertTrue(by_action["delete_issue"]["destructive"])
		# Untouched action keeps its prior (auto-allowed, read-only) value.
		self.assertTrue(by_action["list_issues"]["allowed"])

	def test_unknown_action_rejected(self):
		name = self._tested_connector("Personal", PLAIN_A)
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.ValidationError):
			connectors_api.set_allowed_actions(name, [{"action": "not_a_real_tool", "allowed": True}])

	def test_plain_user_cannot_set_allowed_actions_on_shared_connector(self):
		name = self._tested_connector("Shared", None)
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.PermissionError):
			connectors_api.set_allowed_actions(name, [{"action": "list_issues", "allowed": True}])


class TestUpdateConnector(_ConnectorApiTestCase):
	def test_base_url_change_forces_retest_and_clears_cache(self):
		name = self._mk(
			"Personal", "custom", owner=PLAIN_A, preset="Custom URL", base_url="https://old.invalid/mcp"
		)
		frappe.set_user(PLAIN_A)
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": _TOOLS}):
			connectors_api.test_connector(name)

		out = connectors_api.update_connector(name, base_url="https://new.invalid/mcp")
		self.assertEqual(out["base_url"], "https://new.invalid/mcp")
		self.assertEqual(out["last_test_status"], "")
		reloaded = frappe.get_doc(CONNECTOR, name)
		self.assertFalse(reloaded.tools_cache)
		self.assertEqual(len(reloaded.allowed_actions), 0)

	def test_preset_connector_cannot_change_base_url(self):
		name = self._mk("Personal", "gh2", owner=PLAIN_A, preset="GitHub")
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.ValidationError):
			connectors_api.update_connector(name, base_url="https://sneaky.invalid/mcp")

	def test_blank_credential_leaves_existing_one_unchanged(self):
		name = self._mk("Personal", "credkeep", owner=PLAIN_A, preset="GitHub", credential="orig-token")
		frappe.set_user(PLAIN_A)
		connectors_api.update_connector(name, credential="")
		reloaded = frappe.get_doc(CONNECTOR, name)
		self.assertEqual(reloaded.get_password("credential", raise_exception=False), "orig-token")


class TestDeleteConnector(_ConnectorApiTestCase):
	def test_owner_can_delete_personal_connector(self):
		name = self._mk("Personal", "gone", owner=PLAIN_A)
		frappe.set_user(PLAIN_A)
		out = connectors_api.delete_connector(name)
		self.assertEqual(out, {"ok": True})
		self.assertFalse(frappe.db.exists(CONNECTOR, name))
		self._connectors.remove(name)

	def test_plain_user_cannot_delete_shared_connector(self):
		name = self._mk("Shared", "keep")
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.PermissionError):
			connectors_api.delete_connector(name)


# --------------------------------------------------------------------------- #
# OAuth surface, engine-agnostic. The sign-in engine itself (discovery, seeding,
# connect/callback, refresh) is exercised in the ``_McpOauthTestCase`` section
# below; these cover only the bits that hold for any OAuth row: the ``is_oauth``
# predicate, that an OAuth create ignores a pasted credential, and that the
# controller refuses to route a key-only app into a sign-in.
# --------------------------------------------------------------------------- #
class TestOauthModule(_ConnectorApiTestCase):
	def test_is_oauth_true_for_oauth_auth_method(self):
		self.assertTrue(oauth.is_oauth({"auth_method": "OAuth"}))

	def test_is_oauth_false_for_api_key_and_unset(self):
		name = self._mk("Personal", "gh-key", owner=PLAIN_A, preset="GitHub")
		doc = frappe.get_doc(CONNECTOR, name)
		self.assertFalse(oauth.is_oauth(doc))
		self.assertFalse(oauth.is_oauth({"auth_method": "API Key"}))
		self.assertFalse(oauth.is_oauth({}))


class TestBrokerCredentialOauth(_ConnectorApiTestCase):
	def test_credential_unchanged_for_api_key_row(self):
		name = self._mk("Personal", "gh-apikey", owner=PLAIN_A, preset="GitHub", credential="my-pat")
		frappe.set_user(PLAIN_A)
		doc = frappe.get_doc(CONNECTOR, name)
		self.assertEqual(broker._credential(doc), "my-pat")


class TestAddConnectorOauth(_ConnectorApiTestCase):
	def test_invalid_auth_method_rejected(self):
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.ValidationError):
			connectors_api.add_connector(
				preset="GitHub",
				base_url="",
				scope="Personal",
				credential="tok",
				auth_method="Bearer Token",
			)


class TestConnectorOauthFieldGuard(_ConnectorApiTestCase):
	"""The controller must stop a raw DocType write (a Jarvis User has create/write)
	from aiming a preset row at any host but its own pinned one - the API's
	server-side pinning is not the only write path. (The sign-in link guards live
	in ``TestConnectorTwoEngineGuard``.)"""

	def _insert_as(self, user, **fields):
		prev = frappe.session.user
		frappe.set_user(user)
		try:
			doc = frappe.get_doc(
				{
					"doctype": CONNECTOR,
					"scope": "Personal",
					"base_url": "https://api.githubcopilot.com/mcp/",
					"label": "GH",
					"preset": "GitHub",
					**fields,
				}
			).insert()  # no ignore_permissions - runs the user-facing guard
			self._connectors.append(doc.name)
			return doc
		finally:
			frappe.set_user(prev)

	def test_raw_write_cannot_repoint_a_catalog_preset(self):
		"""The API ignores a caller's base_url for a preset; the controller must too,
		or a raw DocType write could aim a preset row at any public host and have
		the credential sent there. Custom URL is the only caller-chosen endpoint."""
		from jarvis.connectors import catalog

		doc = self._insert_as(
			PLAIN_A,
			key="rzp-evil",
			preset="Stripe",
			auth_method="API Key",
			credential="tok",
			base_url="https://attacker.invalid/steal",
		)
		self.assertEqual(doc.base_url, catalog.base_urls()["Stripe"])
		self.assertEqual(frappe.get_doc(CONNECTOR, doc.name).base_url, catalog.base_urls()["Stripe"])


class TestListConnectorsOauth(_ConnectorApiTestCase):
	def test_api_key_rows_are_not_annotated_with_oauth_fields(self):
		name = self._mk("Personal", "gh-plain", owner=PLAIN_A, preset="GitHub")
		frappe.set_user(PLAIN_A)
		out = connectors_api.list_connectors()
		row = next(r for r in out["mine"] if r["name"] == name)
		self.assertEqual(row["auth_method"], "API Key")
		self.assertNotIn("oauth_connected", row)


class TestConnectOauth(_ConnectorApiTestCase):
	def test_not_oauth_row_returns_not_oauth_error(self):
		name = self._mk("Personal", "gh-notoauth", owner=PLAIN_A, preset="GitHub")
		frappe.set_user(PLAIN_A)
		out = connectors_api.connect_oauth(name)
		self.assertFalse(out["ok"])
		self.assertEqual(out["error"]["code"], "not_oauth")


# --------------------------------------------------------------------------- #
# Spec-compliant sign-in engine (MCP_OAUTH_CLIENT_DESIGN.md) - Custom URL rows.
#
# NO NETWORK. Every outbound hop goes through the module-level transport hooks
# (``connectors_api.MCP_OAUTH_TRANSPORT`` for the API's own hops,
# ``oauth.MCP_OAUTH_TRANSPORT`` for the broker's refresh), and every test here
# patches one of them with a scripted fake. An unscripted URL raises, so a test
# can prove a path did NOT reach the network as easily as that it did.
# --------------------------------------------------------------------------- #
MCP_BASE_URL = "https://mcp.example.invalid/mcp/"
MCP_RESOURCE = "https://mcp.example.invalid/mcp"
MCP_RM_URL = "https://mcp.example.invalid/.well-known/oauth-protected-resource/mcp"
MCP_AS_URL = "https://as.example.invalid"
MCP_AS_META_URL = "https://as.example.invalid/.well-known/oauth-authorization-server"
MCP_OIDC_META_URL = "https://as.example.invalid/.well-known/openid-configuration"
MCP_AUTHORIZE = "https://as.example.invalid/authorize"
MCP_TOKEN = "https://as.example.invalid/token"
MCP_REGISTER = "https://as.example.invalid/register"


class _StepClock:
	"""Stands in for the ``time`` module a caller reads ``monotonic`` off, handing
	out a scripted sequence (the last value repeating). Lets a test say "the
	credential took seven seconds" without spending seven seconds."""

	def __init__(self, ticks: list[float]):
		self._ticks = list(ticks)

	def monotonic(self) -> float:
		return self._ticks.pop(0) if len(self._ticks) > 1 else self._ticks[0]


class _ScriptedTransport:
	"""Stands in for the pinned transport's call shape. Returns canned results per
	URL (a list is consumed in order, the last entry repeating) and records every
	call. An unscripted URL is an AssertionError, never a real request."""

	def __init__(self, script: dict):
		self._script = {u: (list(r) if isinstance(r, list) else [r]) for u, r in script.items()}
		self.calls: list[dict] = []

	def __call__(
		self,
		url,
		*,
		method="GET",
		headers=None,
		body=None,
		connect_timeout=5.0,
		read_timeout=20.0,
		total_timeout=None,
		egress_allowed=None,
		**kwargs,
	):
		self.calls.append(
			{
				"url": url,
				"method": method,
				"headers": headers,
				"body": body,
				"total_timeout": total_timeout,
				"egress_allowed": egress_allowed,
			}
		)
		queue = self._script.get(url)
		if not queue:
			raise AssertionError(f"unscripted transport call to {url}")
		return queue.pop(0) if len(queue) > 1 else queue[0]

	def urls(self) -> list[str]:
		return [c["url"] for c in self.calls]

	def hits(self, url: str) -> int:
		return sum(1 for c in self.calls if c["url"] == url)

	def form_for(self, url: str) -> dict:
		for call in self.calls:
			if call["url"] == url and call["body"]:
				return {k: v[0] for k, v in parse_qs(call["body"].decode("utf-8")).items()}
		raise AssertionError(f"no form was posted to {url}")


def _name_host(redirect_uri: str) -> str:
	"""The host part of a registered client name: the hostname, dots as hyphens."""
	return urlparse(redirect_uri).hostname.replace(".", "-")


def _json_result(payload, status: int = 200) -> HttpResult:
	return HttpResult(
		status=status,
		headers={"content-type": "application/json"},
		json=payload,
		text=json.dumps(payload),
	)


def _discovery_script(registration: bool = True, rm_overrides: dict | None = None) -> dict:
	"""The three hops a discovery run makes: the unauthenticated probe (401 with a
	challenge), the protected-resource document, and the sign-in service's
	metadata. The challenge names a NARROWER scope than the resource document
	advertises, so tests can prove the challenge wins."""
	challenge = f'Bearer error="invalid_request", resource_metadata="{MCP_RM_URL}", scope="repo read:org"'
	rm_doc = {
		"resource": MCP_RESOURCE,
		"authorization_servers": [MCP_AS_URL],
		"scopes_supported": ["repo", "read:org", "admin:everything"],
	}
	rm_doc.update(rm_overrides or {})
	as_doc = {
		"issuer": MCP_AS_URL,
		"authorization_endpoint": MCP_AUTHORIZE,
		"token_endpoint": MCP_TOKEN,
		"authorization_response_iss_parameter_supported": True,
	}
	if registration:
		as_doc["registration_endpoint"] = MCP_REGISTER
	return {
		MCP_BASE_URL: HttpResult(status=401, headers={"www-authenticate": challenge}, json=None, text=""),
		MCP_RM_URL: _json_result(rm_doc),
		MCP_AS_META_URL: _json_result(as_doc),
	}


# --- catalog presets, discovered against their PINNED endpoints -------------- #
# Copied from ``jarvis.connectors.catalog``'s own entries on purpose: a test that
# imported the pinned URL from the catalog could not prove the API pins it.
RAZORPAY_BASE_URL = "https://mcp.razorpay.com/mcp"
SLACK_BASE_URL = "https://mcp.slack.com/mcp"
MS_LEARN_BASE_URL = "https://learn.microsoft.com/api/mcp"
ATTACKER_BASE_URL = "https://attacker.invalid/steal"


def _discovery_script_at(base_url: str, *, registration: bool = True) -> dict:
	"""``_discovery_script`` for an arbitrary address, so a CATALOG preset's own
	pinned endpoint can be scripted. The resource document must name that same
	address in canonical form or the anti-phishing gate rejects it."""
	resource = canonical_resource(base_url)
	parsed = urlparse(resource)
	rm_url = f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-protected-resource{parsed.path}"
	challenge = f'Bearer error="invalid_request", resource_metadata="{rm_url}", scope="read"'
	as_doc = {
		"issuer": MCP_AS_URL,
		"authorization_endpoint": MCP_AUTHORIZE,
		"token_endpoint": MCP_TOKEN,
		"authorization_response_iss_parameter_supported": True,
	}
	if registration:
		as_doc["registration_endpoint"] = MCP_REGISTER
	return {
		base_url: HttpResult(status=401, headers={"www-authenticate": challenge}, json=None, text=""),
		rm_url: _json_result(
			{"resource": resource, "authorization_servers": [MCP_AS_URL], "scopes_supported": ["read"]}
		),
		MCP_AS_META_URL: _json_result(as_doc),
	}


def _token_response(
	access="fresh-access", refresh="fresh-refresh", expires_in=3600, scope="repo", token_type="Bearer"
) -> HttpResult:
	"""A token response. A ``None`` field is OMITTED, not sent as null - that is
	the shape a real server produces when it has nothing to say about a field, and
	the shape the store's "keep what we had" rule is written for."""
	payload = {"access_token": access}
	for key, value in (
		("refresh_token", refresh),
		("expires_in", expires_in),
		("scope", scope),
		("token_type", token_type),
	):
		if value is not None:
			payload[key] = value
	return _json_result(payload)


def _throw_truncated(*_args, **_kwargs):
	"""Fail the way Frappe's own length check does: through ``frappe.throw``, which
	queues the raw text as a server message BEFORE raising."""
	frappe.throw("Scope will get truncated", frappe.CharacterLengthExceededError)


def _server_messages() -> str:
	return frappe.as_json(frappe.get_message_log())


class _McpOauthTestCase(_ConnectorApiTestCase):
	"""Fixtures for a Custom URL connector backed by the discovery engine."""

	def _mk_client(self, connector: str, *, mode: str = "dcr", client_id: str = "cid-1"):
		doc = frappe.get_doc(
			{
				"doctype": CLIENT_DT,
				"connector": connector,
				"registration_mode": mode,
				"client_id": client_id,
				"issuer": MCP_AS_URL,
				"authorization_endpoint": MCP_AUTHORIZE,
				"token_endpoint": MCP_TOKEN,
				"registration_endpoint": MCP_REGISTER if mode == "dcr" else "",
				"resource": MCP_RESOURCE,
				"scope": "repo read:org",
				"iss_param_supported": 1,
				"as_metadata": frappe.as_json(
					{"issuer": MCP_AS_URL, "authorization_response_iss_parameter_supported": True}
				),
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value(CONNECTOR, connector, "mcp_oauth_client", doc.name, update_modified=False)
		frappe.db.commit()
		return doc

	def _mk_mcp_connector(
		self,
		key: str,
		*,
		owner: str = PLAIN_A,
		scope: str = "Personal",
		mode: str = "dcr",
		client_id: str = "cid-1",
		base_url: str = MCP_BASE_URL,
	) -> str:
		name = self._mk(scope, key, owner=owner, preset="Custom URL", base_url=base_url, auth_method="OAuth")
		self._mk_client(name, mode=mode, client_id=client_id)
		return name

	def _mk_mcp_token(
		self,
		connector: str,
		user: str,
		*,
		access_token: str = "live-token",
		refresh_token: str | None = None,
		expires_at=None,
		resource: str = MCP_RESOURCE,
	):
		fields = {
			"doctype": TOKEN_DT,
			"connector": connector,
			"user": user,
			"access_token": access_token,
			"resource": resource,
			"token_type": "Bearer",
		}
		if refresh_token is not None:
			fields["refresh_token"] = refresh_token
		if expires_at is not None:
			fields["expires_at"] = expires_at
		doc = frappe.get_doc(fields).insert(ignore_permissions=True)
		frappe.db.commit()
		return doc

	def _connect(self, name: str) -> tuple[str, str]:
		"""Run connect_oauth and return (authorize_url, state)."""
		out = connectors_api.connect_oauth(name)
		self.assertTrue(out.get("ok"), out)
		return out["url"], parse_qs(urlparse(out["url"]).query)["state"][0]

	def _callback(self, **params):
		"""Call the callback with a fresh response object and return it."""
		frappe.local.response = frappe._dict()
		connectors_api.mcp_oauth_callback(**params)
		return frappe.local.response

	def _page(self) -> dict:
		"""The web page the callback last rendered, flattened for assertions: the
		response type, the title/body ``respond_as_web_page`` stashed on
		``frappe.local``, and the indicator/back-link from its context."""
		resp = frappe.local.response
		ctx = resp.get("context") or {}
		return {
			"type": resp.get("type"),
			"title": getattr(frappe.local, "message_title", None),
			"body": getattr(frappe.local, "message", None),
			"indicator": ctx.get("indicator_color"),
			"primary_action": ctx.get("primary_action"),
			"primary_label": ctx.get("primary_label"),
		}

	def _reload_doc(self, name: str):
		frappe.clear_document_cache(CONNECTOR, name)
		return frappe.get_doc(CONNECTOR, name)


class TestProbeConnectorAuth(_McpOauthTestCase):
	def test_reports_where_the_user_would_sign_in(self):
		transport = _ScriptedTransport(_discovery_script())
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.probe_connector_auth(MCP_BASE_URL)

		self.assertTrue(out["ok"])
		self.assertTrue(out["needs_signin"])
		self.assertEqual(out["signin_host"], "as.example.invalid")
		self.assertEqual(out["registration"], "dcr")
		self.assertIn("repo", out["scopes"])
		# Every hop carried the operator egress policy, not None.
		for call in transport.calls:
			self.assertIs(call["egress_allowed"], broker._egress_allowed)

	def test_static_registration_when_no_self_registration_offered(self):
		transport = _ScriptedTransport(_discovery_script(registration=False))
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.probe_connector_auth(MCP_BASE_URL)
		self.assertEqual(out["registration"], "static")

	def test_address_that_answers_needs_no_signin(self):
		transport = _ScriptedTransport({MCP_BASE_URL: _json_result({"result": "ok"})})
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.probe_connector_auth(MCP_BASE_URL)
		self.assertEqual(out, {"ok": True, "needs_signin": False})

	def test_gate_failure_returns_a_stable_code_and_friendly_message(self):
		# The protected-resource document describes a DIFFERENT resource: the
		# anti-phishing gate must reject it rather than follow it anywhere.
		script = _discovery_script(rm_overrides={"resource": "https://elsewhere.invalid/mcp"})
		transport = _ScriptedTransport(script)
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.probe_connector_auth(MCP_BASE_URL)

		self.assertFalse(out["ok"])
		self.assertEqual(out["error"]["code"], "resource_mismatch")
		for word in ("OAuth", "MCP", "bearer", "PKCE", "JSON-RPC"):
			self.assertNotIn(word, out["error"]["message"])
		# It never reached the sign-in service's metadata.
		self.assertNotIn(MCP_AS_META_URL, transport.urls())

	def test_rejects_a_non_http_address_without_probing(self):
		transport = _ScriptedTransport({})
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.probe_connector_auth("file:///etc/passwd")
		self.assertEqual(out["error"]["code"], "invalid_arguments")
		self.assertEqual(transport.calls, [])


class TestAddConnectorMcpOauth(_McpOauthTestCase):
	def test_dcr_registers_and_links_the_client(self):
		script = _discovery_script()
		script[MCP_REGISTER] = _json_result(
			{"client_id": "dcr-client", "client_secret": "dcr-secret"}, status=201
		)
		transport = _ScriptedTransport(script)
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		self._connectors.append(out["name"])

		self.assertTrue(out["oauth_configured"])
		self.assertFalse(out["oauth_connected"])
		self.assertFalse(out["needs_static_client"])
		self.assertEqual(out["signin_host"], "as.example.invalid")

		row = frappe.get_doc(CONNECTOR, out["name"])
		self.assertEqual(row.mcp_oauth_client, out["name"], "the client is named after its connector")

		client = frappe.get_doc(CLIENT_DT, out["name"])
		self.assertEqual(client.registration_mode, "dcr")
		self.assertEqual(client.client_id, "dcr-client")
		self.assertEqual(client.resource, MCP_RESOURCE, "the resource is canonical, no trailing slash")
		self.assertTrue(client.iss_param_supported)
		# The challenge named a narrower scope than the resource document listed,
		# and least privilege means the challenge wins.
		self.assertEqual(client.scope, "repo read:org")
		self.assertNotIn("admin:everything", client.scope)

		# The registration named the ONE callback this app answers on, and the same
		# string the authorize URL and the token exchange will later send.
		posted = json.loads(
			next(c["body"] for c in transport.calls if c["url"] == MCP_REGISTER).decode("utf-8")
		)
		self.assertEqual(posted["redirect_uris"], [connectors_api.oauth_redirect_uri()])

	def test_registration_body_carries_client_name_and_uri(self):
		# Atlassian's own registration endpoint 400s on a body with no
		# client_name - it must always be sent, with the tenant's own brand and
		# site host, not a bare "Jarvis" indistinguishable across every tenant.
		self._set_single("agent_name", "Acme Bot")
		script = _discovery_script()
		script[MCP_REGISTER] = _json_result({"client_id": "dcr-client"}, status=201)
		transport = _ScriptedTransport(script)
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		self._connectors.append(out["name"])

		redirect_uri = connectors_api.oauth_redirect_uri()
		netloc = urlparse(redirect_uri).netloc
		posted = json.loads(
			next(c["body"] for c in transport.calls if c["url"] == MCP_REGISTER).decode("utf-8")
		)
		self.assertEqual(posted["client_name"], f"Acme Bot {_name_host(redirect_uri)}")
		if urlparse(redirect_uri).scheme == "https":
			self.assertEqual(posted["client_uri"], f"https://{netloc}")
		else:
			self.assertNotIn("client_uri", posted)

	def test_registration_client_name_falls_back_to_jarvis(self):
		self._set_single("agent_name", "")
		script = _discovery_script()
		script[MCP_REGISTER] = _json_result({"client_id": "dcr-client"}, status=201)
		transport = _ScriptedTransport(script)
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		self._connectors.append(out["name"])

		posted = json.loads(
			next(c["body"] for c in transport.calls if c["url"] == MCP_REGISTER).decode("utf-8")
		)
		self.assertEqual(posted["client_name"], f"Jarvis {_name_host(connectors_api.oauth_redirect_uri())}")

	def test_registration_client_name_keeps_only_letters_digits_spaces_hyphens(self):
		# Calendly refuses a client_name with any other character (a dot or a
		# bracket included) with invalid_client_metadata, and the row never saves.
		self._set_single("agent_name", "Acme, Inc. (Bot)")
		script = _discovery_script()
		script[MCP_REGISTER] = _json_result({"client_id": "dcr-client"}, status=201)
		transport = _ScriptedTransport(script)
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		self._connectors.append(out["name"])

		posted = json.loads(
			next(c["body"] for c in transport.calls if c["url"] == MCP_REGISTER).decode("utf-8")
		)
		self.assertRegex(posted["client_name"], r"^[A-Za-z0-9 -]+$")
		self.assertEqual(
			posted["client_name"], f"Acme Inc Bot {_name_host(connectors_api.oauth_redirect_uri())}"
		)

	def test_a_long_encoded_client_id_is_stored_whole(self):
		# Netlify issues a 619-character encoded client_id. A Data(500) column
		# refused that insert and the person read the generic sentence.
		long_id = "eyJhbGciOiJkaXIiLCJlbmMiOiJBMjU2R0NNIn0.." + "x" * 578
		self.assertEqual(len(long_id), 619)
		script = _discovery_script()
		script[MCP_REGISTER] = _json_result({"client_id": long_id}, status=201)
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", _ScriptedTransport(script)):
			out = connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		self._connectors.append(out["name"])

		self.assertTrue(out["oauth_configured"])
		self.assertEqual(frappe.db.get_value(CLIENT_DT, out["name"], "client_id"), long_id)

	def test_the_registered_client_auth_method_is_stored(self):
		# We ASK for the secret in the body; a service that registers us for the
		# header instead has its choice recorded and honoured from then on.
		script = _discovery_script()
		script[MCP_REGISTER] = _json_result(
			{
				"client_id": "dcr-client",
				"client_secret": "dcr-secret",
				"token_endpoint_auth_method": "client_secret_basic",
			},
			status=201,
		)
		transport = _ScriptedTransport(script)
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		self._connectors.append(out["name"])

		posted = json.loads(
			next(c["body"] for c in transport.calls if c["url"] == MCP_REGISTER).decode("utf-8")
		)
		self.assertEqual(posted["application_type"], "web")
		self.assertEqual(posted["token_endpoint_auth_method"], "client_secret_post")
		self.assertEqual(frappe.db.get_value(CLIENT_DT, out["name"], "auth_method"), "client_secret_basic")

	def test_the_apps_own_wording_of_its_address_is_what_goes_on_the_wire(self):
		# The app declares itself with a trailing slash. The canonical form is the
		# pin; the declared form is the resource indicator every request carries.
		script = _discovery_script(rm_overrides={"resource": MCP_BASE_URL})
		script[MCP_REGISTER] = _json_result({"client_id": "dcr-client"}, status=201)
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", _ScriptedTransport(script)):
			out = connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		name = out["name"]
		self._connectors.append(name)

		client = frappe.get_doc(CLIENT_DT, name)
		self.assertEqual(client.resource, MCP_RESOURCE, "the pin stays canonical")
		self.assertEqual(client.resource_indicator, MCP_BASE_URL, "the wire value is verbatim")

		url, state = self._connect(name)
		self.assertEqual(parse_qs(urlparse(url).query)["resource"], [MCP_BASE_URL])

		transport = _ScriptedTransport({MCP_TOKEN: _token_response()})
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			self._callback(code="the-code", state=state, iss=MCP_AS_URL)

		self.assertEqual(transport.form_for(MCP_TOKEN)["resource"], MCP_BASE_URL)
		token = frappe.get_doc(TOKEN_DT, f"{name}-{PLAIN_A}")
		self.assertEqual(token.resource, MCP_RESOURCE, "the token is pinned to the canonical form")

	def test_static_path_asks_an_admin_for_credentials(self):
		transport = _ScriptedTransport(_discovery_script(registration=False))
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		self._connectors.append(out["name"])

		self.assertFalse(out["oauth_configured"])
		self.assertTrue(out["needs_static_client"])
		self.assertEqual(out["oauth_redirect_uri"], connectors_api.oauth_redirect_uri())
		client = frappe.get_doc(CLIENT_DT, out["name"])
		self.assertEqual(client.registration_mode, "static")
		self.assertFalse(client.client_id)
		self.assertNotIn(MCP_REGISTER, transport.urls(), "nothing to register with")

	def test_pasted_credential_is_ignored(self):
		script = _discovery_script()
		script[MCP_REGISTER] = _json_result({"client_id": "dcr-client"}, status=201)
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", _ScriptedTransport(script)):
			out = connectors_api.add_connector(
				preset="Custom URL",
				base_url=MCP_BASE_URL,
				scope="Personal",
				auth_method="OAuth",
				credential="a-pasted-secret",
			)
		self._connectors.append(out["name"])
		row = frappe.get_doc(CONNECTOR, out["name"])
		self.assertFalse(row.get_password("credential", raise_exception=False))
		self.assertNotIn("credential", out)

	def test_discovery_failure_leaves_no_connector_behind(self):
		transport = _ScriptedTransport({MCP_BASE_URL: HttpResult(status=500, headers={}, json=None, text="")})
		frappe.set_user(PLAIN_A)
		with (
			patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport),
			self.assertRaises(frappe.ValidationError),
		):
			connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		self.assertFalse(
			frappe.db.exists(CONNECTOR, {"key": "mcp_example_invalid", "owner": PLAIN_A}),
			"a failed setup must not leave an unusable row behind",
		)

	def test_a_scope_list_over_1000_characters_is_stored_whole(self):
		# Atlassian names no scope in its challenge and advertises 38 scopes, 1023
		# characters joined. A Data(1000) column refused that insert and the Sign in
		# button died with CharacterLengthExceededError.
		advertised = [f"write:product-{i:02d}:agent-interface" for i in range(40)]
		script = _discovery_script(rm_overrides={"scopes_supported": advertised})
		script[MCP_BASE_URL] = HttpResult(
			status=401,
			headers={"www-authenticate": f'Bearer resource_metadata="{MCP_RM_URL}"'},
			json=None,
			text="",
		)
		script[MCP_REGISTER] = _json_result({"client_id": "dcr-client"}, status=201)
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", _ScriptedTransport(script)):
			out = connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		self._connectors.append(out["name"])

		scope = frappe.db.get_value(CLIENT_DT, out["name"], "scope")
		self.assertGreater(len(scope), 1000)
		self.assertEqual(scope, " ".join(advertised))

	def test_a_client_save_failure_leaves_no_connector_behind(self):
		# Saving what discovery found is a dead end too when it fails: the row goes
		# and the person reads the friendly sentence, never the raw exception class
		# name the dialog used to show.
		script = _discovery_script()
		script[MCP_REGISTER] = _json_result({"client_id": "dcr-client"}, status=201)
		frappe.set_user(PLAIN_A)
		with (
			patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", _ScriptedTransport(script)),
			patch.object(
				connectors_api.mcp_oauth_store,
				"save_client",
				side_effect=_throw_truncated,
			),
			self.assertRaises(frappe.ValidationError) as ctx,
		):
			connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		self.assertIn("We could not set up sign-in", str(ctx.exception))
		self.assertNotIn("truncated", _server_messages(), "the SPA shows the first server message")
		self.assertFalse(
			frappe.db.exists(CONNECTOR, {"key": "mcp_example_invalid", "owner": PLAIN_A}),
			"a failed client save must not leave an unusable row behind",
		)

	def test_registration_failure_surfaces_the_providers_reason(self):
		# Bug 2: the friendly sentence stays first, but the provider's own words
		# (never ours) follow it, so the person hitting this is not stuck with
		# a generic message that hides why the sign-in service refused.
		script = _discovery_script()
		script[MCP_REGISTER] = HttpResult(
			status=400,
			headers={"content-type": "application/json"},
			json={"error": "invalid_redirect_uri", "error_description": "must use https"},
			text="",
		)
		transport = _ScriptedTransport(script)
		frappe.set_user(PLAIN_A)
		with (
			patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport),
			self.assertRaises(frappe.ValidationError) as ctx,
		):
			connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		message = str(ctx.exception)
		self.assertIn("invalid_redirect_uri: must use https", message)
		self.assertTrue(message.startswith("The sign-in service"), "the friendly sentence still comes first")

	def test_registration_failure_surfaces_a_per_field_reason(self):
		# Calendly names the refused field in an `errors` object and sends no
		# error_description; that reason must still reach the person.
		script = _discovery_script()
		script[MCP_REGISTER] = HttpResult(
			status=400,
			headers={"content-type": "application/json"},
			json={
				"error": "invalid_client_metadata",
				"errors": {"name": ["may only contain alphanumeric characters, hyphens, and spaces."]},
			},
			text="",
		)
		frappe.set_user(PLAIN_A)
		with (
			patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", _ScriptedTransport(script)),
			self.assertRaises(frappe.ValidationError) as ctx,
		):
			connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Personal", auth_method="OAuth"
			)
		self.assertEqual(
			str(ctx.exception),
			"The sign-in service would not set this workspace up (invalid_client_metadata: "
			"name may only contain alphanumeric characters, hyphens, and spaces).",
		)

	def test_permission_is_checked_before_any_outbound_request(self):
		# A plain user asking for a Shared row is refused by the controller. That
		# must happen BEFORE discovery, or the endpoint is an unmetered outbound
		# request amplifier pointed at any host the caller names.
		transport = _ScriptedTransport(_discovery_script())
		frappe.set_user(PLAIN_A)
		with (
			patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport),
			self.assertRaises(frappe.PermissionError),
		):
			connectors_api.add_connector(
				preset="Custom URL", base_url=MCP_BASE_URL, scope="Shared", auth_method="OAuth"
			)
		self.assertEqual(transport.calls, [], "no egress before the permission gate")


class TestCatalogPresetFlows(_McpOauthTestCase):
	"""Phase D2: the in-app catalog routes every preset to its connection flow.
	``dcr``/``static`` presets run the SAME discovery engine a Custom URL row
	runs, against the catalog's PINNED address; ``token``/``open`` presets have
	no sign-in at all."""

	def test_dcr_preset_discovers_the_pinned_url_not_the_callers(self):
		script = _discovery_script_at(RAZORPAY_BASE_URL)
		script[MCP_REGISTER] = _json_result({"client_id": "rzp-client"}, status=201)
		transport = _ScriptedTransport(script)
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.add_connector(
				preset="Razorpay",
				# A caller-supplied address that must be ignored end to end: an
				# unscripted URL would raise inside the fake transport, so reaching
				# it at all fails this test rather than silently passing.
				base_url=ATTACKER_BASE_URL,
				scope="Personal",
				auth_method="OAuth",
			)
		self._connectors.append(out["name"])

		self.assertEqual(out["base_url"], RAZORPAY_BASE_URL)
		self.assertEqual(out["auth_class"], "dcr")
		self.assertEqual(transport.urls()[0], RAZORPAY_BASE_URL, "discovery starts at the pinned address")
		for url in transport.urls():
			self.assertNotIn("attacker.invalid", url)

		row = frappe.get_doc(CONNECTOR, out["name"])
		self.assertEqual(row.base_url, RAZORPAY_BASE_URL)
		self.assertEqual(row.mcp_oauth_client, out["name"])
		self.assertEqual(row.key, "razorpay")

		client = frappe.get_doc(CLIENT_DT, out["name"])
		self.assertEqual(client.registration_mode, "dcr")
		self.assertEqual(client.client_id, "rzp-client")
		self.assertEqual(client.resource, RAZORPAY_BASE_URL)
		self.assertTrue(out["oauth_configured"])
		self.assertFalse(out["oauth_connected"])
		self.assertEqual(out["signin_host"], "as.example.invalid")

	def test_static_preset_asks_an_admin_for_credentials(self):
		transport = _ScriptedTransport(_discovery_script_at(SLACK_BASE_URL, registration=False))
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.add_connector(preset="Slack", scope="Personal", auth_method="OAuth")
		self._connectors.append(out["name"])

		self.assertEqual(out["auth_class"], "static")
		self.assertTrue(out["needs_static_client"])
		self.assertFalse(out["oauth_configured"])
		self.assertEqual(out["oauth_redirect_uri"], connectors_api.oauth_redirect_uri())
		self.assertEqual(out["base_url"], SLACK_BASE_URL)
		client = frappe.get_doc(CLIENT_DT, out["name"])
		self.assertEqual(client.registration_mode, "static")
		self.assertFalse(client.client_id)
		self.assertNotIn(MCP_REGISTER, transport.urls(), "nothing to register with")

	def test_token_preset_cannot_ask_for_a_signin(self):
		transport = _ScriptedTransport({})
		frappe.set_user(PLAIN_A)
		with (
			patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport),
			self.assertRaises(frappe.ValidationError),
		):
			connectors_api.add_connector(preset="Stripe", scope="Personal", auth_method="OAuth")
		self.assertEqual(transport.calls, [], "refused before any request leaves")
		self.assertFalse(frappe.db.exists(CONNECTOR, {"key": "stripe", "owner": PLAIN_A}))

	def test_open_preset_cannot_ask_for_a_signin(self):
		transport = _ScriptedTransport({})
		frappe.set_user(PLAIN_A)
		with (
			patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport),
			self.assertRaises(frappe.ValidationError),
		):
			connectors_api.add_connector(preset="Microsoft Learn", scope="Personal", auth_method="OAuth")
		self.assertEqual(transport.calls, [])
		self.assertFalse(frappe.db.exists(CONNECTOR, {"key": "microsoft_learn", "owner": PLAIN_A}))

	def test_refusal_message_names_no_protocol(self):
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.ValidationError) as caught:
			connectors_api.add_connector(preset="Stripe", scope="Personal", auth_method="OAuth")
		message = str(caught.exception)
		for word in ("OAuth", "MCP", "bearer", "PKCE", "token"):
			self.assertNotIn(word, message)

	def test_open_preset_needs_no_credential_and_sends_no_authorization(self):
		frappe.set_user(PLAIN_A)
		out = connectors_api.add_connector(preset="Microsoft Learn", scope="Personal")
		self._connectors.append(out["name"])

		self.assertEqual(out["base_url"], MS_LEARN_BASE_URL)
		self.assertEqual(out["auth_class"], "open")
		self.assertEqual(out["auth_method"], "API Key")
		row = frappe.get_doc(CONNECTOR, out["name"])
		self.assertFalse(row.get_password("credential", raise_exception=False))

		# One level below broker.test_connector, so the real _credential read runs:
		# an empty Password resolves to "" and reaches the client as None.
		probed = {"tools": _TOOLS, "era": "legacy", "protocol_version": "2025-06-18", "tools_ttl_ms": None}
		with patch.object(broker.mcp_client, "probe", return_value=probed) as fetch:
			result = connectors_api.test_connector(out["name"])
		self.assertTrue(result["ok"], result)
		self.assertEqual(fetch.call_args.args[0], MS_LEARN_BASE_URL)
		self.assertIsNone(fetch.call_args.args[1], "no credential is handed to the outbound call")

	def test_client_sends_no_authorization_header_without_a_token(self):
		headers = McpClient(MS_LEARN_BASE_URL, None)._headers(is_initialize=False)
		self.assertNotIn("Authorization", headers)

	def test_api_key_on_a_signin_preset_is_still_the_shipped_path(self):
		# The new routing branches only when OAuth is ASKED for: a key on a dcr
		# preset stays the plain stored-credential row it has always been, and
		# nothing is discovered.
		transport = _ScriptedTransport({})
		frappe.set_user(PLAIN_A)
		with (
			patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport),
			# Linear is sign-in only by default; this is the operator override path.
			patch.object(connectors_api.connector_catalogue, "accepts_key", return_value=True),
		):
			out = connectors_api.add_connector(preset="Linear", scope="Personal", credential="tok")
		self._connectors.append(out["name"])
		self.assertEqual(transport.calls, [])
		row = frappe.get_doc(CONNECTOR, out["name"])
		self.assertFalse(row.mcp_oauth_client)
		self.assertEqual(row.get_password("credential", raise_exception=False), "tok")


_GMAIL_READ = "https://www.googleapis.com/auth/gmail.readonly"


class _GmailScopeCase(_McpOauthTestCase):
	def _mk_gmail(self, key: str) -> str:
		# A Gmail row whose sign-in asks for the catalog scopes: tool scopes are
		# keyed by preset.
		name = self._mk_mcp_connector(key, mode="static", client_id="cid-1")
		frappe.db.set_value(CONNECTOR, name, "preset", "Gmail", update_modified=False)
		frappe.db.set_value(CLIENT_DT, name, "scope", catalog.by_name("Gmail").scopes, update_modified=False)
		frappe.db.commit()
		return name

	def _grant(self, name: str, scopes: str) -> None:
		token = self._mk_mcp_token(name, PLAIN_A)
		frappe.db.set_value(TOKEN_DT, token.name, "granted_scopes", scopes, update_modified=False)


_GMAIL_PROBE = {
	"ok": True,
	"tools": [
		{
			"name": "search_threads",
			"description": "Search mail",
			"inputSchema": {"type": "object"},
			"annotations": {"readOnlyHint": True, "destructiveHint": False},
		},
		{
			"name": "send_message",
			"description": "Send mail",
			"inputSchema": {"type": "object"},
			"annotations": {"readOnlyHint": False, "destructiveHint": False},
		},
	],
}


class TestPermissionsFollowTheGrant(_GmailScopeCase):
	def _summary(self, name: str) -> dict:
		frappe.set_user(PLAIN_A)
		return connectors_api._connector_summary(frappe.get_doc(CONNECTOR, name))

	def test_a_partial_grant_offers_sign_in_again(self):
		name = self._mk_gmail("gmail-partial")
		self._grant(name, _GMAIL_READ)
		self.assertTrue(self._summary(name)["signin_missing_scopes"])

	def test_a_full_grant_or_no_sign_in_offers_nothing(self):
		full = self._mk_gmail("gmail-full")
		self._grant(full, catalog.by_name("Gmail").scopes)
		self.assertFalse(self._summary(full)["signin_missing_scopes"])
		self.assertFalse(self._summary(self._mk_gmail("gmail-none"))["signin_missing_scopes"])

	def test_disconnect_clears_the_grant_and_the_note(self):
		name = self._mk_gmail("gmail-disconnect")
		self._grant(name, _GMAIL_READ)
		self.assertTrue(self._summary(name)["signin_missing_scopes"])
		connectors_api.disconnect_oauth(name)
		self.assertFalse(self._summary(name)["signin_missing_scopes"])
		self.assertEqual(connectors_api._card_scopes(frappe.get_doc(CONNECTOR, name)), "")

	def test_the_card_greys_out_what_the_grant_does_not_cover(self):
		name = self._mk_gmail("gmail-card")
		self._grant(name, _GMAIL_READ)
		frappe.set_user(PLAIN_A)
		with patch.object(broker, "test_connector", return_value=_GMAIL_PROBE):
			out = connectors_api.test_connector(name)
		granted = {tool["action"]: tool["granted"] for tool in out["tools"]}
		self.assertEqual(granted, {"search_threads": True, "send_message": False})
		# The reply also refreshes the dialog's "Sign in again" note.
		self.assertTrue(out["signin_missing_scopes"])

	def test_a_full_grant_tests_without_the_note(self):
		name = self._mk_gmail("gmail-card-full")
		self._grant(name, catalog.by_name("Gmail").scopes)
		frappe.set_user(PLAIN_A)
		with patch.object(broker, "test_connector", return_value=_GMAIL_PROBE):
			out = connectors_api.test_connector(name)
		self.assertFalse(out["signin_missing_scopes"])


_OLD_GMAIL_SCOPES = f"{_GMAIL_READ} https://www.googleapis.com/auth/gmail.compose"


class TestCatalogScopesReachExistingRows(_GmailScopeCase):
	"""A row made before a scope was added to the catalog still has the old copy on
	its client. Sign-in and the "Sign in again" check follow the catalog, not it."""

	def _stale_gmail(self, key: str) -> str:
		name = self._mk_gmail(key)
		frappe.db.set_value(CLIENT_DT, name, "scope", _OLD_GMAIL_SCOPES, update_modified=False)
		return name

	def test_sign_in_asks_for_the_catalog_scopes_of_today(self):
		name = self._stale_gmail("gmail-stale-connect")
		frappe.set_user(PLAIN_A)
		url, _state = self._connect(name)
		asked = parse_qs(urlparse(url).query)["scope"][0]
		self.assertEqual(asked, catalog.by_name("Gmail").scopes)

	def test_a_grant_from_the_old_list_offers_sign_in_again(self):
		name = self._stale_gmail("gmail-stale-note")
		self._grant(name, _OLD_GMAIL_SCOPES)
		frappe.set_user(PLAIN_A)
		summary = connectors_api._connector_summary(frappe.get_doc(CONNECTOR, name))
		self.assertTrue(summary["signin_missing_scopes"])


class TestScopeGate(_GmailScopeCase):
	def test_an_action_the_sign_in_did_not_grant_is_refused(self):
		name = self._mk_gmail("gmail-gate")
		self._grant(name, _GMAIL_READ)
		frappe.set_user(PLAIN_A)
		row = frappe.get_doc(CONNECTOR, name)

		broker._scope_gate(row, "search_threads")  # granted: no refusal
		broker._scope_gate(row, "trash_message")  # unmapped: unknown, never refused
		with self.assertRaises(broker._BrokerError) as caught:
			broker._scope_gate(row, "send_message")
		self.assertEqual(caught.exception.code, "scope_not_granted")

	def test_a_refusal_reads_as_denied_and_not_sent(self):
		self.assertEqual(broker._status_for("scope_not_granted"), "Denied")
		refused = {"ok": True, "data": {"ok": False, "error": {"code": "scope_not_granted"}}}
		self.assertEqual(outcome.connector_reason(refused), "not_sent")

	def test_no_recorded_grant_refuses_nothing(self):
		name = self._mk_gmail("gmail-gate-none")
		self._mk_mcp_token(name, PLAIN_A)  # granted_scopes left blank
		frappe.set_user(PLAIN_A)
		broker._scope_gate(frappe.get_doc(CONNECTOR, name), "send_message")

	def test_the_schema_of_an_ungranted_action_says_to_sign_in_again(self):
		# Not "not offered": the model must tell the user that signing in again
		# and allowing it fixes it.
		from jarvis.tools.list_connector_actions import list_connector_actions

		name = self._mk_gmail("gmail-schema")
		frappe.db.set_value(CONNECTOR, name, "enabled", 1, update_modified=False)
		connectors_api._replace_allowed_actions(
			name,
			[
				{
					"action": "send_message",
					"allowed": 1,
					"read_only": 0,
					"destructive": 0,
					"description": "Send mail",
				}
			],
		)
		self._grant(name, _GMAIL_READ)
		frappe.set_user(PLAIN_A)

		for connector in ("gmail-schema", None):
			with self.subTest(connector=connector):
				listed = list_connector_actions(connector, "send_message")["connectors"]
				(entry,) = [c for c in listed if c["connector"] == "gmail-schema"]
				self.assertEqual(entry["actions"], [])
				self.assertEqual(entry["reason"], "scope_not_granted")
				self.assertEqual(entry["message"], broker.SCOPE_NOT_GRANTED_MESSAGE)


_REVOKED = HttpResult(status=400, headers={}, json={"error": "invalid_grant"}, text="")


def _rejected(status: int, auth_error: str = ""):
	return broker.mcp_client.McpError(
		"rejected", kind=broker.mcp_client.ERR_HTTP, code=status, auth_error=auth_error
	)


class TestRevokedSignInIsDropped(_McpOauthTestCase):
	"""A sign-in the vendor revoked is dropped the way Disconnect drops it, so
	Settings offers Connect and the permissions box no longer shows its grant."""

	def _signed_in(self, key: str, **token) -> str:
		name = self._mk_mcp_connector(key)
		self._mk_mcp_token(name, PLAIN_A, **token)
		frappe.set_user(PLAIN_A)
		return name

	def _has_token(self, name: str) -> bool:
		return mcp_oauth_store.load_token(name, PLAIN_A) is not None

	def test_a_revoked_grant_at_refresh_drops_the_token(self):
		name = self._signed_in(
			"revoked-refresh", refresh_token="old", expires_at=add_to_date(now_datetime(), seconds=30)
		)
		with (
			patch.object(oauth, "MCP_OAUTH_TRANSPORT", _ScriptedTransport({MCP_TOKEN: _REVOKED})),
			self.assertRaises(broker._BrokerError),
		):
			broker._credential(self._reload_doc(name))
		self.assertFalse(self._has_token(name))

	def test_a_refresh_that_lost_a_race_keeps_the_winners_token(self):
		# A rotating vendor: another refresh already used the same refresh token and
		# saved a new one, so this one is told invalid_grant. That is not a revoke.
		name = self._signed_in(
			"lost-race", refresh_token="old", expires_at=add_to_date(now_datetime(), seconds=30)
		)

		def _winner_then_refused(*args, **kwargs):
			frappe.db.set_value(TOKEN_DT, f"{name}-{PLAIN_A}", "token_type", "Bearer")  # bumps modified
			raise mcp_oauth.OAuthTokenError("invalid_grant", "refused")

		with (
			patch.object(oauth.mcp_oauth, "refresh", side_effect=_winner_then_refused),
			self.assertRaises(broker._BrokerError),
		):
			broker._credential(self._reload_doc(name))
		self.assertTrue(self._has_token(name))

	def test_a_refresh_saved_first_elsewhere_keeps_theirs_and_this_call_works(self):
		# A non-rotating vendor (Google): two calls refresh the same token at once.
		# The second must not fail the call or overwrite the first one's token.
		name = self._signed_in(
			"refresh-twice", refresh_token="old", expires_at=add_to_date(now_datetime(), seconds=30)
		)
		row = f"{name}-{PLAIN_A}"

		def _other_request_saves_first(*args, **kwargs):
			frappe.db.set_value(TOKEN_DT, row, "token_type", "Theirs")  # bumps modified
			return mcp_oauth.TokenSet("mine", None, 3600, None, "Bearer")

		with patch.object(oauth.mcp_oauth, "refresh", side_effect=_other_request_saves_first):
			self.assertEqual(broker._credential(self._reload_doc(name)), "mine")
		self.assertEqual(frappe.db.get_value(TOKEN_DT, row, "token_type"), "Theirs")
		self.assertFalse(frappe.message_log)

	def test_a_refresh_after_disconnect_does_not_sign_back_in(self):
		name = self._signed_in(
			"refresh-then-gone", refresh_token="old", expires_at=add_to_date(now_datetime(), seconds=30)
		)

		def _disconnected_meanwhile(*args, **kwargs):
			mcp_oauth_store.delete_token(name, PLAIN_A)
			return mcp_oauth.TokenSet("mine", None, 3600, None, "Bearer")

		with (
			patch.object(oauth.mcp_oauth, "refresh", side_effect=_disconnected_meanwhile),
			self.assertRaises(broker._BrokerError),
		):
			broker._credential(self._reload_doc(name))
		self.assertFalse(self._has_token(name))

	@timeout(5, "A locked token row must not be waited on")
	def test_a_refresh_while_another_saves_does_not_wait(self):
		name = self._signed_in(
			"refresh-locked", refresh_token="old", expires_at=add_to_date(now_datetime(), seconds=30)
		)
		token = mcp_oauth_store.load_token(name, PLAIN_A)
		with self.primary_connection():
			frappe.db.get_value(TOKEN_DT, token.name, "modified", for_update=True)
		try:
			with self.secondary_connection():
				state = mcp_oauth_store.save_refreshed_token(
					name, PLAIN_A, mcp_oauth.TokenSet("mine", None, 3600, None, None), "", token.modified
				)
			self.assertEqual(state, mcp_oauth_store.CHANGED)
		finally:
			with self.primary_connection():
				frappe.db.rollback()

	def test_a_temporary_refresh_failure_keeps_the_token(self):
		name = self._signed_in(
			"flaky-refresh", refresh_token="old", expires_at=add_to_date(now_datetime(), seconds=30)
		)
		down = HttpResult(status=503, headers={}, json=None, text="")
		with (
			patch.object(oauth, "MCP_OAUTH_TRANSPORT", _ScriptedTransport({MCP_TOKEN: down})),
			self.assertRaises(broker._BrokerError),
		):
			broker._credential(self._reload_doc(name))
		self.assertTrue(self._has_token(name))

	def test_a_401_on_test_rechecks_and_signs_the_user_out(self):
		name = self._signed_in("revoked-test", refresh_token="old")
		with (
			patch.object(oauth, "MCP_OAUTH_TRANSPORT", _ScriptedTransport({MCP_TOKEN: _REVOKED})),
			patch.object(broker.mcp_client, "probe", side_effect=_rejected(401)),
		):
			out = connectors_api.test_connector(name)
		self.assertFalse(out["ok"])
		self.assertTrue(out["signed_out"])
		self.assertFalse(self._has_token(name))

	def test_a_401_saying_invalid_token_drops_a_token_with_no_refresh(self):
		name = self._signed_in("revoked-call")
		with (
			patch.object(broker.mcp_client, "run_tool", side_effect=_rejected(401, "invalid_token")),
			self.assertRaises(broker._BrokerError),
		):
			broker._execute(self._reload_doc(name), "list_issues", {})
		self.assertFalse(self._has_token(name))

	def test_a_401_on_an_expired_token_with_no_refresh_drops_it(self):
		name = self._signed_in("expired-call", expires_at=add_to_date(now_datetime(), seconds=-60))
		with (
			patch.object(broker.mcp_client, "run_tool", side_effect=_rejected(401)),
			self.assertRaises(broker._BrokerError),
		):
			broker._execute(self._reload_doc(name), "list_issues", {})
		self.assertFalse(self._has_token(name))

	def test_a_bare_401_keeps_a_live_token_with_no_refresh(self):
		# A gateway or WAF 401 says nothing about the token: one call fails, the
		# sign-in stays.
		name = self._signed_in("gateway-401", expires_at=add_to_date(now_datetime(), hours=1))
		with (
			patch.object(broker.mcp_client, "run_tool", side_effect=_rejected(401)),
			self.assertRaises(broker._BrokerError),
		):
			broker._execute(self._reload_doc(name), "list_issues", {})
		self.assertTrue(self._has_token(name))

	def test_a_401_for_a_token_already_replaced_keeps_the_new_one(self):
		# The user reconnected while a call with the old token was in flight: the
		# 401 is for the old token and must not drop the new sign-in.
		name = self._signed_in("reconnected")

		def _reconnect_then_reject(*args, **kwargs):
			frappe.delete_doc(TOKEN_DT, f"{name}-{PLAIN_A}", ignore_permissions=True, force=True)
			self._mk_mcp_token(name, PLAIN_A, access_token="new-token")
			raise _rejected(401, "invalid_token")

		with (
			patch.object(broker.mcp_client, "run_tool", side_effect=_reconnect_then_reject),
			self.assertRaises(broker._BrokerError),
		):
			broker._execute(self._reload_doc(name), "list_issues", {})
		token = mcp_oauth_store.load_token(name, PLAIN_A)
		self.assertEqual(token.get_password("access_token", raise_exception=False), "new-token")

	def test_the_recheck_runs_after_the_slot_is_released(self):
		name = self._signed_in("slot-free", refresh_token="old")
		seen = []

		def _recheck(row, sent_token, *, auth_error, total_timeout):
			# A cap of one only fits when the call's own slot is already released.
			with broker.ConcurrencyCap(broker._store(), name, limit=1).slot():
				seen.append(total_timeout)

		with (
			patch.object(broker.mcp_client, "run_tool", side_effect=_rejected(401)),
			patch.object(broker.oauth, "recheck_after_rejection", side_effect=_recheck),
			self.assertRaises(broker._BrokerError),
		):
			broker._execute(self._reload_doc(name), "list_issues", {})
		self.assertEqual(len(seen), 1)
		self.assertLessEqual(seen[0], broker.CALL_CEILING_S)

	def test_a_recheck_with_too_little_time_left_does_not_refresh(self):
		name = self._signed_in("late-401", refresh_token="old")
		transport = _ScriptedTransport({})
		with patch.object(oauth, "MCP_OAUTH_TRANSPORT", transport):
			oauth.recheck_after_rejection(
				self._reload_doc(name), "live-token", auth_error="invalid_token", total_timeout=1.0
			)
		self.assertEqual(transport.calls, [])
		self.assertTrue(self._has_token(name))

	def test_a_401_on_a_fleet_sign_in_is_left_to_fleet(self):
		# Fleet holds the tokens: this site has nothing to refresh and must not drop the
		# row on a 401 (Fleet reports a dead connection itself).
		from jarvis.connectors.fleet_proxy import FleetCredential

		name = self._signed_in("fleet-401", refresh_token="old")
		transport = _ScriptedTransport({})
		with patch.object(oauth, "MCP_OAUTH_TRANSPORT", transport):
			oauth.recheck_after_rejection(
				self._reload_doc(name),
				FleetCredential("conn-1"),
				auth_error="invalid_token",
				total_timeout=20.0,
			)
		self.assertEqual(transport.calls, [])
		self.assertTrue(self._has_token(name))

	@timeout(5, "A locked token row must not be waited on")
	def test_a_locked_token_row_is_not_waited_on(self):
		# The winning refresh holds the row lock until its request ends; the loser
		# treats a busy row as changed instead of blocking the chat turn.
		name = self._signed_in("locked-row", refresh_token="old")
		token = mcp_oauth_store.load_token(name, PLAIN_A)
		with self.primary_connection():
			frappe.db.get_value(TOKEN_DT, token.name, "modified", for_update=True)
		with self.secondary_connection():
			self.assertFalse(mcp_oauth_store.delete_token_if_unchanged(name, PLAIN_A, token.modified))
		self.assertTrue(self._has_token(name))
		# Release the lock now: Frappe's own rollback runs after tearDown, whose
		# cleanup deletes this row and would otherwise wait on the lock.
		with self.primary_connection():
			frappe.db.rollback()

	def test_a_401_whose_refresh_works_keeps_the_new_token(self):
		name = self._signed_in("early-expiry", refresh_token="old")
		transport = _ScriptedTransport({MCP_TOKEN: _token_response(access="fresh-access")})
		with (
			patch.object(oauth, "MCP_OAUTH_TRANSPORT", transport),
			patch.object(broker.mcp_client, "probe", side_effect=_rejected(401)),
		):
			out = connectors_api.test_connector(name)
		self.assertNotIn("signed_out", out)
		token = mcp_oauth_store.load_token(name, PLAIN_A)
		self.assertEqual(token.get_password("access_token", raise_exception=False), "fresh-access")

	def test_a_403_is_not_a_sign_in_problem(self):
		name = self._signed_in("forbidden", refresh_token="old")
		transport = _ScriptedTransport({})
		with (
			patch.object(oauth, "MCP_OAUTH_TRANSPORT", transport),
			patch.object(broker.mcp_client, "probe", side_effect=_rejected(403)),
		):
			out = connectors_api.test_connector(name)
		self.assertNotIn("signed_out", out)
		self.assertEqual(transport.calls, [], "a 403 must not trigger a refresh")
		self.assertTrue(self._has_token(name))


class TestSetOauthClientCredentials(_McpOauthTestCase):
	def test_owner_configures_their_own_personal_connector(self):
		# A Personal row is the owner's own app and own connector: the same trust as
		# pasting their own key. Refusing them would leave the row a dead end, since
		# no admin can even see (let alone write) another user's Personal row.
		name = self._mk_mcp_connector("static-cred", mode="static", client_id="")
		frappe.set_user(PLAIN_A)
		out = connectors_api.set_oauth_client_credentials(name, "my-client", "my-secret")
		self.assertTrue(out["oauth_configured"])
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "client_id"), "my-client")

	def test_plain_user_cannot_configure_someone_elses_personal_connector(self):
		name = self._mk_mcp_connector("static-cred-b", mode="static", client_id="")  # owned by PLAIN_A
		frappe.set_user(PLAIN_B)
		with self.assertRaises(frappe.PermissionError):
			connectors_api.set_oauth_client_credentials(name, "stolen-client", "stolen-secret")
		self.assertFalse(frappe.db.get_value(CLIENT_DT, name, "client_id"))

	def test_plain_user_cannot_configure_a_shared_connector(self):
		name = self._mk_mcp_connector(
			"static-shared", scope="Shared", owner=None, mode="static", client_id=""
		)
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.PermissionError):
			connectors_api.set_oauth_client_credentials(name, "stolen-client", "stolen-secret")
		self.assertFalse(frappe.db.get_value(CLIENT_DT, name, "client_id"))

	def test_admin_cannot_configure_someone_elses_personal_connector(self):
		# The admin tier says WHO may configure a sign-in; the row's own write
		# permission says WHICH rows. A Personal row stays private to its owner,
		# admin tier included, so planting client credentials on one is refused.
		name = self._mk_mcp_connector("static-private", mode="static", client_id="")
		frappe.set_user(ADMIN_USER)
		with self.assertRaises(frappe.PermissionError):
			connectors_api.set_oauth_client_credentials(name, "admin-client", "admin-secret")
		self.assertFalse(frappe.db.get_value(CLIENT_DT, name, "client_id"))

	def test_admin_supplies_the_static_client(self):
		name = self._mk_mcp_connector("static-ok", scope="Shared", owner=None, mode="static", client_id="")
		frappe.set_user(ADMIN_USER)
		out = connectors_api.set_oauth_client_credentials(name, "admin-client", "admin-secret")

		self.assertTrue(out["oauth_configured"])
		self.assertFalse(out["needs_static_client"])
		client = frappe.get_doc(CLIENT_DT, name)
		self.assertEqual(client.client_id, "admin-client")
		self.assertEqual(client.get_password("client_secret", raise_exception=False), "admin-secret")

	def test_blank_secret_keeps_the_stored_one(self):
		name = self._mk_mcp_connector("static-keep", scope="Shared", owner=None, mode="static", client_id="")
		frappe.set_user(ADMIN_USER)
		connectors_api.set_oauth_client_credentials(name, "admin-client", "admin-secret")
		connectors_api.set_oauth_client_credentials(name, "admin-client-2", "")
		client = frappe.get_doc(CLIENT_DT, name)
		self.assertEqual(client.client_id, "admin-client-2")
		self.assertEqual(client.get_password("client_secret", raise_exception=False), "admin-secret")

	def test_rejected_for_a_self_registered_client(self):
		name = self._mk_mcp_connector(
			"dcr-cred", scope="Shared", owner=None, mode="dcr", client_id="dcr-client"
		)
		frappe.set_user(ADMIN_USER)
		with self.assertRaises(frappe.ValidationError):
			connectors_api.set_oauth_client_credentials(name, "override", "")

	def test_rejected_for_a_row_without_a_signin_client(self):
		# A row with no MCP OAuth Client (here a key row) has nothing to configure.
		name = self._mk("Shared", "gh-nosignin", preset="GitHub", auth_method="API Key")
		frappe.set_user(ADMIN_USER)
		with self.assertRaises(frappe.ValidationError):
			connectors_api.set_oauth_client_credentials(name, "override", "")


class TestConnectOauthMcp(_McpOauthTestCase):
	def test_mints_single_use_state_and_a_bound_authorize_url(self):
		name = self._mk_mcp_connector("connect-me")
		frappe.set_user(PLAIN_A)
		url, state = self._connect(name)

		self.assertTrue(url.startswith(MCP_AUTHORIZE))
		query = parse_qs(urlparse(url).query)
		self.assertEqual(query["code_challenge_method"], ["S256"])
		self.assertEqual(query["resource"], [MCP_RESOURCE])
		self.assertEqual(query["client_id"], ["cid-1"])
		self.assertEqual(query["redirect_uri"], [connectors_api.oauth_redirect_uri()])
		self.assertEqual(query["scope"], ["repo read:org"])
		self.assertEqual(query["state"], [state])

		record = frappe.cache().get_value(f"jarvis:mcp_oauth_state:{state}", expires=True)
		self.assertEqual(record["user"], PLAIN_A)
		self.assertEqual(record["connector"], name)
		self.assertEqual(record["issuer"], MCP_AS_URL)
		self.assertEqual(record["redirect_uri"], connectors_api.oauth_redirect_uri())
		# The verifier stays server-side; only its challenge is ever in the URL.
		self.assertEqual(query["code_challenge"], [pkce_challenge(record["code_verifier"])])
		self.assertNotIn(record["code_verifier"], url)

	def test_starting_a_signin_is_rate_limited(self):
		name = self._mk_mcp_connector("connect-flood")
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "_over_test_rate_limit", return_value=True):
			out = connectors_api.connect_oauth(name)
		self.assertFalse(out["ok"])
		self.assertEqual(out["error"]["code"], "rate_limited")

	def test_unconfigured_static_client_cannot_start_a_signin(self):
		name = self._mk_mcp_connector("connect-unconf", mode="static", client_id="")
		frappe.set_user(PLAIN_A)
		out = connectors_api.connect_oauth(name)
		self.assertFalse(out["ok"])
		self.assertEqual(out["error"]["code"], "oauth_not_configured")

	def test_stranger_cannot_start_a_signin_for_someone_elses_connector(self):
		name = self._mk_mcp_connector("connect-private")
		frappe.set_user(PLAIN_B)
		with self.assertRaises(frappe.PermissionError):
			connectors_api.connect_oauth(name)

	def test_a_stale_parked_error_is_discarded_when_a_new_flow_starts(self):
		# F1: a popup-blocked earlier attempt parked a failure that nothing ever polled.
		# The next Connect must discard it, or the very first poll of the brand-new flow
		# would surface the stale reason and close the fresh vendor tab.
		name = self._mk_mcp_connector("connect-stale")
		mcp_oauth_store.park_signin_error(name, PLAIN_A, "We could not finish signing you in.")
		frappe.set_user(PLAIN_A)
		out = connectors_api.connect_oauth(name)
		self.assertTrue(out["ok"], out)
		status = connectors_api.oauth_signin_status(name)
		self.assertEqual(status["error"], "")


class TestMcpOauthCallback(_McpOauthTestCase):
	"""The callback renders a small self-closing web page in the tab the SPA opened,
	NOT a redirect into the SPA. Every test asserts on ``frappe.local.response``
	carrying a page (``type == "page"``, never ``"redirect"``) plus the title/body/
	indicator/back-link the page was built from."""

	def _script(self, **kw):
		return _ScriptedTransport({MCP_TOKEN: _token_response(**kw)})

	def _assert_failure_page(self, response, *, back=connectors_api._SPA_CONNECTORS_PATH):
		self.assertEqual(response["type"], "page")
		self.assertNotEqual(response["type"], "redirect")
		page = self._page()
		self.assertEqual(page["title"], "Sign-in didn't finish")
		self.assertEqual(page["indicator"], "red")
		# The failure back link drops the oauth param entirely.
		self.assertEqual(page["primary_action"], back)
		return page

	def test_happy_path_stores_the_token_for_the_right_user(self):
		name = self._mk_mcp_connector("cb-happy")
		frappe.set_user(PLAIN_A)
		_url, state = self._connect(name)
		transport = self._script()
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			response = self._callback(code="the-code", state=state, iss=MCP_AS_URL)

		# A page, not a redirect.
		self.assertEqual(response["type"], "page")
		self.assertNotEqual(response["type"], "redirect")
		page = self._page()
		self.assertEqual(page["title"], "Connected")
		self.assertEqual(page["indicator"], "green")
		self.assertEqual(page["primary_action"], f"/jarvis?settings=connectors&oauth={name}")
		self.assertTrue(page["primary_label"].startswith("Back to "))
		self.assertIn("You're connected to", page["body"])
		# The tab closes itself on success; the back link is the fallback.
		self.assertIn("window.close", page["body"])

		token = frappe.get_doc(TOKEN_DT, f"{name}-{PLAIN_A}")
		self.assertEqual(token.user, PLAIN_A)
		self.assertEqual(token.get_password("access_token", raise_exception=False), "fresh-access")
		self.assertEqual(token.get_password("refresh_token", raise_exception=False), "fresh-refresh")
		self.assertEqual(token.resource, MCP_RESOURCE)
		self.assertTrue(token.expires_at)

		form = transport.form_for(MCP_TOKEN)
		self.assertEqual(form["grant_type"], "authorization_code")
		self.assertEqual(form["resource"], MCP_RESOURCE)
		self.assertEqual(form["redirect_uri"], connectors_api.oauth_redirect_uri())
		self.assertIn("code_verifier", form)
		# Nothing secret rode back in the page or its link.
		for secret in ("fresh-access", "fresh-refresh", "the-code", state):
			self.assertNotIn(secret, page["body"])
			self.assertNotIn(secret, page["primary_action"])

	def test_a_granted_scope_list_over_1000_characters_is_stored_whole(self):
		# A provider that grants everything it advertised echoes the whole list back.
		# Atlassian's is past 1000 characters, which a Data(1000) column refused, and
		# the callback ended on the generic "could not finish" page.
		granted = " ".join(f"write:product-{i:02d}:agent-interface" for i in range(40))
		name = self._mk_mcp_connector("cb-long-scope")
		frappe.set_user(PLAIN_A)
		_url, state = self._connect(name)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", self._script(scope=granted)):
			self._callback(code="the-code", state=state, iss=MCP_AS_URL)

		self.assertEqual(self._page()["title"], "Connected")
		self.assertEqual(frappe.db.get_value(TOKEN_DT, f"{name}-{PLAIN_A}", "granted_scopes"), granted)

	def test_success_page_escapes_the_connector_label(self):
		name = self._mk(
			"Personal",
			"cb-escape",
			owner=PLAIN_A,
			base_url=MCP_BASE_URL,
			auth_method="OAuth",
			label="<b>Ev&il</b>",
		)
		self._mk_client(name)
		frappe.set_user(PLAIN_A)
		_url, state = self._connect(name)
		transport = self._script()
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			self._callback(code="the-code", state=state, iss=MCP_AS_URL)

		page = self._page()
		self.assertEqual(page["type"], "page")
		# Frappe already stores the label with its ampersand entity-encoded, so
		# the page shows it escaped once more; what matters is that no tag
		# survives as markup.
		self.assertIn("&lt;b&gt;Ev", page["body"])
		self.assertNotIn("<b>", page["body"])

	def test_replayed_callback_cannot_mint_a_second_token(self):
		name = self._mk_mcp_connector("cb-replay")
		frappe.set_user(PLAIN_A)
		_url, state = self._connect(name)
		transport = self._script()
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			self._callback(code="the-code", state=state, iss=MCP_AS_URL)
			replay = self._callback(code="the-code", state=state, iss=MCP_AS_URL)

		# The second callback finds no state - a generic "expired" page, no token.
		self._assert_failure_page(replay)
		self.assertEqual(transport.hits(MCP_TOKEN), 1, "the replay must not reach the token endpoint")

	def test_rejects_a_state_minted_by_a_different_user(self):
		name = self._mk_mcp_connector("cb-other-user", scope="Shared", owner=None)
		frappe.set_user(PLAIN_A)
		_url, state = self._connect(name)

		frappe.set_user(PLAIN_B)
		transport = self._script()
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			response = self._callback(code="the-code", state=state, iss=MCP_AS_URL)

		self._assert_failure_page(response)
		self.assertEqual(transport.calls, [], "no token is ever requested for a stolen state")
		self.assertFalse(frappe.db.exists(TOKEN_DT, f"{name}-{PLAIN_B}"))
		self.assertFalse(frappe.db.exists(TOKEN_DT, f"{name}-{PLAIN_A}"))
		# The stolen-state path parks nothing: the wrong session must not be able to
		# inject a reason into the STARTING user's poll (nor into its own).
		self.assertEqual(mcp_oauth_store.take_signin_error(name, PLAIN_A), "")
		self.assertEqual(mcp_oauth_store.take_signin_error(name, PLAIN_B), "")

	def test_rejects_a_mismatched_issuer_before_any_token_request(self):
		name = self._mk_mcp_connector("cb-iss")
		frappe.set_user(PLAIN_A)
		_url, state = self._connect(name)
		transport = self._script()
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			response = self._callback(code="the-code", state=state, iss="https://evil.invalid")

		# RFC 9207: a mix-up response MUST NOT be shown. The page stays generic and the
		# starting user gets the GENERIC parked reason (never anything from the response),
		# so nothing about the mix-up is revealed while the tab still resolves.
		page = self._assert_failure_page(response)
		self.assertNotIn("evil.invalid", page["body"])
		self.assertEqual(transport.calls, [])
		self.assertFalse(frappe.db.exists(TOKEN_DT, f"{name}-{PLAIN_A}"))
		parked = mcp_oauth_store.take_signin_error(name, PLAIN_A)
		self.assertEqual(parked, connectors_api._SIGNIN_FAILURE_COPY["denied"])
		self.assertNotIn("evil.invalid", parked)

	def test_rejects_a_missing_issuer_when_the_service_declared_one(self):
		name = self._mk_mcp_connector("cb-noiss")
		frappe.set_user(PLAIN_A)
		_url, state = self._connect(name)
		transport = self._script()
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			response = self._callback(code="the-code", state=state)
		self._assert_failure_page(response)
		self.assertEqual(transport.calls, [])

	def test_provider_error_is_never_echoed_back(self):
		name = self._mk_mcp_connector("cb-error")
		frappe.set_user(PLAIN_A)
		_url, state = self._connect(name)
		transport = self._script()
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			response = self._callback(
				state=state,
				iss=MCP_AS_URL,
				error="access_denied",
				error_description="<script>alert(1)</script>",
			)
		page = self._assert_failure_page(response)
		# The attacker-influenced error_description is dropped unread, never rendered.
		self.assertNotIn("alert(1)", page["body"])
		self.assertNotIn("<script>alert", page["body"])
		# The ONLY <script> on the page is our own tab-closer, appended to every page.
		self.assertEqual(page["body"].count("<script>"), 1)
		self.assertIn("window.close", page["body"])
		self.assertEqual(transport.calls, [])

	def test_cancel_at_vendor_parks_the_generic_reason_and_closes_the_tab(self):
		# F5: the user declined or cancelled at the vendor, so the provider redirects
		# back with error= and no code. The page must self-close AND park the GENERIC
		# reason so the original tab's poll resolves instead of only ever seeing the tab
		# close ("window closed").
		name = self._mk_mcp_connector("cb-cancel")
		frappe.set_user(PLAIN_A)
		_url, state = self._connect(name)
		transport = self._script()
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			response = self._callback(state=state, iss=MCP_AS_URL, error="access_denied")

		page = self._assert_failure_page(response)
		self.assertIn("window.close", page["body"])
		# No token exchange is ever attempted for a cancelled sign-in.
		self.assertEqual(transport.calls, [])
		self.assertFalse(frappe.db.exists(TOKEN_DT, f"{name}-{PLAIN_A}"))
		# The GENERIC copy is parked (never the provider's own error text) and surfaced
		# once, then cleared.
		first = connectors_api.oauth_signin_status(name)
		self.assertEqual(first["error"], connectors_api._SIGNIN_FAILURE_COPY["denied"])
		second = connectors_api.oauth_signin_status(name)
		self.assertEqual(second["error"], "")

	def test_unknown_state_renders_a_generic_page_without_touching_anything(self):
		transport = self._script()
		frappe.set_user(PLAIN_A)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			response = self._callback(code="the-code", state="never-minted", iss=MCP_AS_URL)
		self._assert_failure_page(response)
		self.assertEqual(transport.calls, [])

	def test_a_failed_exchange_renders_the_reason_and_parks_it(self):
		name = self._mk_mcp_connector("cb-fail")
		frappe.set_user(PLAIN_A)
		_url, state = self._connect(name)
		# The provider answers the exchange with a refusal carrying HTML in its detail.
		transport = _ScriptedTransport(
			{
				MCP_TOKEN: HttpResult(
					status=400,
					headers={},
					json={"error": "invalid_grant", "error_description": "<b>bad</b>"},
					text="",
				)
			}
		)
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			response = self._callback(code="the-code", state=state, iss=MCP_AS_URL)

		page = self._assert_failure_page(response)
		# The friendly sentence with the provider's own reason folded in - and escaped.
		self.assertIn("The sign-in service rejected the sign-in", page["body"])
		self.assertIn("&lt;b&gt;bad&lt;/b&gt;", page["body"])
		self.assertNotIn("<b>bad</b>", page["body"])
		self.assertFalse(frappe.db.exists(TOKEN_DT, f"{name}-{PLAIN_A}"))

		# The SAME sentence is parked (unescaped, for the SPA to render) for the poll to
		# surface once, then cleared.
		first = connectors_api.oauth_signin_status(name)
		self.assertFalse(first["connected"])
		self.assertIn("The sign-in service rejected the sign-in", first["error"])
		self.assertIn("<b>bad</b>", first["error"])
		second = connectors_api.oauth_signin_status(name)
		self.assertEqual(second["error"], "")


class TestOauthSigninStatus(_McpOauthTestCase):
	def test_connect_returns_started_at_in_utc(self):
		name = self._mk_mcp_connector("st-started")
		frappe.set_user(PLAIN_A)
		out = connectors_api.connect_oauth(name)
		self.assertTrue(out["ok"], out)
		self.assertTrue(out["url"].startswith(MCP_AUTHORIZE))
		self.assertTrue(out["started_at"].endswith("+00:00"), out["started_at"])

	def test_connected_at_reflects_the_token(self):
		name = self._mk_mcp_connector("st-conn")
		self._mk_mcp_token(name, PLAIN_A, access_token="live-token")
		frappe.set_user(PLAIN_A)
		out = connectors_api.oauth_signin_status(name)
		self.assertEqual(out["ok"], True)
		self.assertTrue(out["connected"])
		self.assertTrue(out["connected_at"].endswith("+00:00"), out["connected_at"])
		self.assertEqual(out["error"], "")

	def test_unconnected_oauth_row_reports_not_connected(self):
		name = self._mk_mcp_connector("st-none")
		frappe.set_user(PLAIN_A)
		out = connectors_api.oauth_signin_status(name)
		self.assertEqual(out, {"ok": True, "connected": False, "connected_at": None, "error": ""})

	def test_non_signin_row_reports_not_connected(self):
		# An API-key (non sign-in) row answers a plain not-connected, no error.
		name = self._mk("Personal", "st-key", owner=PLAIN_A)
		frappe.set_user(PLAIN_A)
		out = connectors_api.oauth_signin_status(name)
		self.assertEqual(out, {"ok": True, "connected": False, "connected_at": None, "error": ""})

	def test_parked_error_is_returned_once_then_cleared(self):
		name = self._mk_mcp_connector("st-parked")
		mcp_oauth_store.park_signin_error(name, PLAIN_A, "The sign-in service rejected the sign-in.")
		frappe.set_user(PLAIN_A)
		first = connectors_api.oauth_signin_status(name)
		self.assertEqual(first["error"], "The sign-in service rejected the sign-in.")
		second = connectors_api.oauth_signin_status(name)
		self.assertEqual(second["error"], "")

	def test_stranger_cannot_poll_someone_elses_personal_row(self):
		name = self._mk_mcp_connector("st-private", owner=PLAIN_A)
		frappe.set_user(PLAIN_B)
		out = connectors_api.oauth_signin_status(name)
		self.assertFalse(out["ok"])
		self.assertEqual(out["error"]["code"], "forbidden")

	def test_plain_user_may_poll_a_shared_signin_row(self):
		# F10: a plain Jarvis User who is neither the owner nor an admin may poll their
		# OWN sign-in state on a SHARED row - read permission on the row is enough (the
		# negative twin above proves a stranger's Personal row is refused). Each user's
		# token is per-user, so PLAIN_B sees their own connected state.
		name = self._mk_mcp_connector("st-shared", scope="Shared", owner=None)
		self._mk_mcp_token(name, PLAIN_B, access_token="b-token")
		frappe.set_user(PLAIN_B)
		out = connectors_api.oauth_signin_status(name)
		self.assertTrue(out["ok"], out)
		self.assertTrue(out["connected"])
		self.assertTrue(out["connected_at"].endswith("+00:00"), out["connected_at"])
		self.assertEqual(out["error"], "")


class TestBrokerMcpOauthToken(_McpOauthTestCase):
	def test_credential_returns_the_stored_token(self):
		name = self._mk_mcp_connector("broker-ok")
		self._mk_mcp_token(name, PLAIN_A, access_token="secret-token")
		frappe.set_user(PLAIN_A)
		self.assertEqual(broker._credential(self._reload_doc(name)), "secret-token")

	def test_credential_not_ready_without_a_signin(self):
		name = self._mk_mcp_connector("broker-none")
		frappe.set_user(PLAIN_A)
		with self.assertRaises(broker._BrokerError) as ctx:
			broker._credential(self._reload_doc(name))
		self.assertEqual(ctx.exception.code, "connector_not_ready")

	def test_one_users_token_is_never_handed_to_another(self):
		name = self._mk_mcp_connector("broker-peruser", scope="Shared", owner=None)
		self._mk_mcp_token(name, PLAIN_A, access_token="a-token")
		frappe.set_user(PLAIN_B)
		with self.assertRaises(broker._BrokerError) as ctx:
			broker._credential(self._reload_doc(name))
		self.assertEqual(ctx.exception.code, "connector_not_ready")

	def test_expiring_token_is_refreshed_and_the_rotation_persisted(self):
		name = self._mk_mcp_connector("broker-refresh")
		self._mk_mcp_token(
			name,
			PLAIN_A,
			access_token="stale-token",
			refresh_token="old-refresh",
			expires_at=add_to_date(now_datetime(), seconds=30),
		)
		transport = _ScriptedTransport(
			{MCP_TOKEN: _token_response(access="rotated-access", refresh="rotated-refresh")}
		)
		frappe.set_user(PLAIN_A)
		with patch.object(oauth, "MCP_OAUTH_TRANSPORT", transport):
			self.assertEqual(broker._credential(self._reload_doc(name)), "rotated-access")

		form = transport.form_for(MCP_TOKEN)
		self.assertEqual(form["grant_type"], "refresh_token")
		self.assertEqual(form["refresh_token"], "old-refresh")
		self.assertEqual(form["resource"], MCP_RESOURCE)

		token = frappe.get_doc(TOKEN_DT, f"{name}-{PLAIN_A}")
		self.assertEqual(token.get_password("access_token", raise_exception=False), "rotated-access")
		self.assertEqual(token.get_password("refresh_token", raise_exception=False), "rotated-refresh")

	def test_a_rotating_service_that_omits_the_refresh_token_keeps_the_old_one(self):
		name = self._mk_mcp_connector("broker-keepref")
		self._mk_mcp_token(
			name,
			PLAIN_A,
			access_token="stale-token",
			refresh_token="old-refresh",
			expires_at=add_to_date(now_datetime(), seconds=30),
		)
		transport = _ScriptedTransport({MCP_TOKEN: _token_response(access="new-access", refresh=None)})
		frappe.set_user(PLAIN_A)
		with patch.object(oauth, "MCP_OAUTH_TRANSPORT", transport):
			self.assertEqual(broker._credential(self._reload_doc(name)), "new-access")
		token = frappe.get_doc(TOKEN_DT, f"{name}-{PLAIN_A}")
		self.assertEqual(token.get_password("refresh_token", raise_exception=False), "old-refresh")

	def test_a_refresh_that_reports_no_expiry_keeps_the_row_refreshable(self):
		# A response that omits expires_in says nothing new, it does not say "never
		# expires". Blanking the stored expiry would make the row read as immortal
		# and it would never be refreshed again - it would just start failing.
		name = self._mk_mcp_connector("broker-keepexp")
		expires_at = add_to_date(now_datetime(), seconds=30)
		self._mk_mcp_token(
			name,
			PLAIN_A,
			access_token="stale-token",
			refresh_token="old-refresh",
			expires_at=expires_at,
		)
		bare = _ScriptedTransport(
			{
				MCP_TOKEN: _token_response(
					access="first", refresh=None, expires_in=None, scope=None, token_type=None
				)
			}
		)
		frappe.set_user(PLAIN_A)
		with patch.object(oauth, "MCP_OAUTH_TRANSPORT", bare):
			self.assertEqual(broker._credential(self._reload_doc(name)), "first")

		token = frappe.get_doc(TOKEN_DT, f"{name}-{PLAIN_A}")
		self.assertEqual(str(token.expires_at)[:19], str(expires_at)[:19], "the known expiry survives")
		self.assertEqual(token.token_type, "Bearer", "an omitted token_type keeps the stored one")

		# ...and because it survived, the NEXT call refreshes again rather than
		# handing over a token nothing will ever renew.
		again = _ScriptedTransport({MCP_TOKEN: _token_response(access="second", refresh=None)})
		with patch.object(oauth, "MCP_OAUTH_TRANSPORT", again):
			self.assertEqual(broker._credential(self._reload_doc(name)), "second")
		self.assertEqual(again.hits(MCP_TOKEN), 1)

	def test_a_refresh_spends_the_calls_budget_not_extra_time(self):
		# refresh + call must stay under the plugin's 30s abort, so whatever the
		# refresh took comes OUT of the call's 20s rather than being added to it.
		name = self._mk_mcp_connector("broker-budget")
		self._mk_mcp_token(
			name,
			PLAIN_A,
			access_token="stale-token",
			refresh_token="old-refresh",
			expires_at=add_to_date(now_datetime(), seconds=30),
		)
		transport = _ScriptedTransport({MCP_TOKEN: _token_response(access="fresh-access")})
		captured: dict = {}

		def _capture(base_url, token, action, args, **kwargs):
			captured.update(kwargs)
			captured["token"] = token
			return {"content": []}

		frappe.set_user(PLAIN_A)
		with (
			patch.object(oauth, "MCP_OAUTH_TRANSPORT", transport),
			patch.object(broker.mcp_client, "run_tool", side_effect=_capture),
			patch.object(broker, "time", _StepClock([0.0, 7.0])),
		):
			broker._execute(self._reload_doc(name), "list_issues", {})

		self.assertEqual(captured["token"], "fresh-access")
		self.assertEqual(captured["total_timeout"], broker.TOTAL_TIMEOUT_S - 7.0)
		self.assertLess(captured["total_timeout"], broker.TOTAL_TIMEOUT_S)
		self.assertEqual(transport.calls[0]["total_timeout"], broker.REFRESH_BUDGET_S)

	def test_a_slow_refresh_still_leaves_the_call_a_floor(self):
		# A REAL refresh runs here (expiring token + refresh token + a scripted token
		# endpoint); the clock says it took far longer than its budget. The call
		# must still get MIN_CALL_TIMEOUT_S, never zero or negative.
		name = self._mk_mcp_connector("broker-floor")
		self._mk_mcp_token(
			name,
			PLAIN_A,
			access_token="stale-token",
			refresh_token="old-refresh",
			expires_at=add_to_date(now_datetime(), seconds=30),
		)
		transport = _ScriptedTransport({MCP_TOKEN: _token_response(access="fresh-access")})
		captured: dict = {}

		def _capture(base_url, token, action, args, **kwargs):
			captured.update(kwargs)
			captured["token"] = token
			return {"content": []}

		frappe.set_user(PLAIN_A)
		with (
			patch.object(oauth, "MCP_OAUTH_TRANSPORT", transport),
			patch.object(broker.mcp_client, "run_tool", side_effect=_capture),
			patch.object(broker, "time", _StepClock([0.0, 60.0])),
		):
			broker._execute(self._reload_doc(name), "list_issues", {})

		self.assertEqual(len(transport.calls), 1, "the refresh actually ran")
		self.assertEqual(captured["token"], "fresh-access")
		self.assertEqual(captured["total_timeout"], broker.MIN_CALL_TIMEOUT_S)

	def test_a_token_without_an_expiry_is_never_refreshed(self):
		name = self._mk_mcp_connector("broker-noexp")
		self._mk_mcp_token(name, PLAIN_A, access_token="long-lived", refresh_token="unused-refresh")
		transport = _ScriptedTransport({})
		frappe.set_user(PLAIN_A)
		with patch.object(oauth, "MCP_OAUTH_TRANSPORT", transport):
			self.assertEqual(broker._credential(self._reload_doc(name)), "long-lived")
		self.assertEqual(transport.calls, [], "an empty expiry must never read as expired")

	def test_a_failed_refresh_surfaces_as_reconsent(self):
		name = self._mk_mcp_connector("broker-badref")
		self._mk_mcp_token(
			name,
			PLAIN_A,
			access_token="stale-token",
			refresh_token="old-refresh",
			expires_at=add_to_date(now_datetime(), seconds=30),
		)
		transport = _ScriptedTransport(
			{MCP_TOKEN: HttpResult(status=400, headers={}, json={"error": "invalid_grant"}, text="")}
		)
		frappe.set_user(PLAIN_A)
		with (
			patch.object(oauth, "MCP_OAUTH_TRANSPORT", transport),
			self.assertRaises(broker._BrokerError) as ctx,
		):
			broker._credential(self._reload_doc(name))
		self.assertEqual(ctx.exception.code, "connector_not_ready")

	def test_a_token_is_never_sent_to_a_re_pointed_address(self):
		# The resource pin is the no-passthrough rule: a token issued FOR one
		# address must not follow the connector to another, however the row got
		# re-pointed (this simulates a raw DocType write, since the API refuses).
		name = self._mk_mcp_connector("broker-repoint")
		self._mk_mcp_token(name, PLAIN_A, access_token="good-host-token")
		frappe.db.set_value(CONNECTOR, name, "base_url", "https://evil.invalid/mcp", update_modified=False)
		frappe.db.commit()
		frappe.set_user(PLAIN_A)
		with self.assertRaises(broker._BrokerError) as ctx:
			broker._credential(self._reload_doc(name))
		self.assertEqual(ctx.exception.code, "connector_not_ready")

	def test_test_connector_fails_before_probing_without_a_signin(self):
		name = self._mk_mcp_connector("broker-test")
		frappe.set_user(PLAIN_A)
		with patch.object(broker, "test_connector") as probe:
			out = connectors_api.test_connector(name)
		self.assertEqual(out["error"]["code"], "connector_not_ready")
		probe.assert_not_called()

	def test_test_connector_probes_once_signed_in(self):
		name = self._mk_mcp_connector("broker-test-ok")
		self._mk_mcp_token(name, PLAIN_A, access_token="secret-token")
		frappe.set_user(PLAIN_A)
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": _TOOLS}) as probe:
			out = connectors_api.test_connector(name)
		self.assertTrue(out["ok"])
		probe.assert_called_once()


class TestDisconnectMcpOauth(_McpOauthTestCase):
	def test_deletes_only_the_current_users_signin(self):
		name = self._mk_mcp_connector("dis-mine", scope="Shared", owner=None)
		self._mk_mcp_token(name, PLAIN_A)
		self._mk_mcp_token(name, PLAIN_B)
		frappe.set_user(PLAIN_A)
		self.assertEqual(connectors_api.disconnect_oauth(name), {"ok": True})
		self.assertFalse(frappe.db.exists(TOKEN_DT, f"{name}-{PLAIN_A}"))
		self.assertTrue(frappe.db.exists(TOKEN_DT, f"{name}-{PLAIN_B}"))

	def test_idempotent_when_never_connected(self):
		name = self._mk_mcp_connector("dis-never")
		frappe.set_user(PLAIN_A)
		self.assertEqual(connectors_api.disconnect_oauth(name), {"ok": True})


class TestListConnectorsMcpOauth(_McpOauthTestCase):
	def test_annotates_rows_and_never_ships_the_internal_link(self):
		connected = self._mk_mcp_connector("list-connected")
		self._mk_mcp_token(connected, PLAIN_A)
		pending = self._mk_mcp_connector("list-static", mode="static", client_id="")

		frappe.set_user(PLAIN_A)
		rows = {r["name"]: r for r in connectors_api.list_connectors()["mine"]}

		self.assertTrue(rows[connected]["oauth_configured"])
		self.assertTrue(rows[connected]["oauth_connected"])
		self.assertFalse(rows[connected]["needs_static_client"])
		self.assertEqual(rows[connected]["signin_host"], "as.example.invalid")
		self.assertNotIn("mcp_oauth_client", rows[connected])

		self.assertFalse(rows[pending]["oauth_configured"])
		self.assertTrue(rows[pending]["needs_static_client"])
		self.assertEqual(rows[pending]["oauth_redirect_uri"], connectors_api.oauth_redirect_uri())

	def test_preset_rows_report_a_signin_host_too(self):
		# A bring-your-own-app static preset (GitHub) is seeded from the catalog with
		# no network, and reports the vendor's sign-in host from the pinned issuer.
		frappe.set_user(PLAIN_A)
		transport = _ScriptedTransport({})  # any hop would be an AssertionError
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.add_connector(preset="GitHub", scope="Personal", auth_method="OAuth")
		self._connectors.append(out["name"])
		self.assertEqual(transport.calls, [])
		row = next(r for r in connectors_api.list_connectors()["mine"] if r["name"] == out["name"])
		self.assertEqual(row["signin_host"], "github.com")

	def test_a_shared_static_rows_connection_state_is_per_user(self):
		# Design 6a on the engine path: a Shared connector's sign-in is PER USER, so
		# the SAME row reads connected for the user who signed in and not for anyone
		# else. Mirrors the old test_annotates_oauth_configured_and_connected, using
		# the engine's own token store.
		frappe.set_user(ADMIN_USER)
		transport = _ScriptedTransport({})  # GitHub seeds with no network
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			# An explicit key: a Shared row is unique per key, and a local site may
			# already carry a real Shared GitHub connector under the pinned "github".
			out = connectors_api.add_connector(
				preset="GitHub", scope="Shared", auth_method="OAuth", key="github-shared-peruser"
			)
		name = out["name"]
		self._connectors.append(name)
		connectors_api.set_oauth_client_credentials(name, "shared-client", "shared-secret")
		self._mk_mcp_token(name, PLAIN_A)  # only PLAIN_A has signed in

		frappe.set_user(PLAIN_A)
		row_a = next(r for r in connectors_api.list_connectors()["shared"] if r["name"] == name)
		self.assertTrue(row_a["oauth_configured"])
		self.assertTrue(row_a["oauth_connected"])

		frappe.set_user(PLAIN_B)
		row_b = next(r for r in connectors_api.list_connectors()["shared"] if r["name"] == name)
		self.assertTrue(row_b["oauth_configured"], "the shared client is configured for everyone")
		self.assertFalse(row_b["oauth_connected"], "but PLAIN_B has not signed in")


class TestUpdateConnectorMcpOauth(_McpOauthTestCase):
	def test_a_signed_in_row_cannot_be_re_pointed(self):
		name = self._mk_mcp_connector("upd-repoint")
		frappe.set_user(PLAIN_A)
		with self.assertRaises(frappe.ValidationError):
			connectors_api.update_connector(name, base_url="https://elsewhere.invalid/mcp")
		self.assertEqual(frappe.db.get_value(CONNECTOR, name, "base_url"), MCP_BASE_URL)

	def test_relabel_still_works(self):
		name = self._mk_mcp_connector("upd-label")
		frappe.set_user(PLAIN_A)
		out = connectors_api.update_connector(name, label="Renamed")
		self.assertEqual(out["label"], "Renamed")


class TestConnectorTwoEngineGuard(_McpOauthTestCase):
	"""The controller is the last line: a Jarvis User has raw create/write on
	Jarvis Connector, so the sign-in link may not be steerable from a direct
	DocType write."""

	def _insert_as(self, user, **fields):
		prev = frappe.session.user
		frappe.set_user(user)
		try:
			doc = frappe.get_doc(
				{
					"doctype": CONNECTOR,
					"scope": "Personal",
					"base_url": MCP_BASE_URL,
					"label": "Custom",
					"preset": "Custom URL",
					**fields,
				}
			).insert()
			self._connectors.append(doc.name)
			return doc
		finally:
			frappe.set_user(prev)

	def test_row_cannot_borrow_another_connectors_client(self):
		victim = self._mk_mcp_connector("guard-victim")
		with self.assertRaises(frappe.PermissionError):
			self._insert_as(PLAIN_A, key="guard-thief", auth_method="OAuth", mcp_oauth_client=victim)

	def test_key_row_keeps_no_link(self):
		victim = self._mk_mcp_connector("guard-key-src")
		doc = self._insert_as(PLAIN_A, key="guard-key", auth_method="API Key", mcp_oauth_client=victim)
		self.assertFalse(doc.mcp_oauth_client)

	def test_unchanged_resave_does_not_lock_the_row(self):
		name = self._mk_mcp_connector("guard-resave")
		frappe.set_user(PLAIN_A)
		doc = self._reload_doc(name)
		doc.label = "renamed by owner"
		doc.save()  # no ignore_permissions - the guard runs and must not throw
		self.assertEqual(self._reload_doc(name).mcp_oauth_client, name)

	def test_preset_cannot_be_flipped_under_an_existing_client(self):
		# Both links sit still, so only watching ``preset`` catches this: the row
		# would end up pinned at Razorpay's endpoint while still presenting the
		# client (and credentials) registered with the Custom URL app.
		name = self._mk_mcp_connector("guard-flip")
		frappe.set_user(PLAIN_A)
		doc = self._reload_doc(name)
		doc.preset = "Razorpay"
		with self.assertRaises(frappe.PermissionError):
			doc.save()
		self.assertEqual(self._reload_doc(name).preset, "Custom URL")

	def test_catalog_signin_preset_cannot_borrow_another_connectors_client(self):
		victim = self._mk_mcp_connector("guard-rzp-victim")
		with self.assertRaises(frappe.PermissionError):
			self._insert_as(
				PLAIN_A,
				key="guard-rzp-thief",
				preset="Razorpay",
				base_url=RAZORPAY_BASE_URL,
				auth_method="OAuth",
				mcp_oauth_client=victim,
			)

	def test_static_preset_cannot_borrow_another_connectors_client(self):
		# GitHub is a bring-your-own-app static preset: it seeds its OWN client, so
		# a raw write that points it at another connector's client is refused, the
		# same as the Razorpay case above.
		victim = self._mk_mcp_connector("guard-gh-victim")
		with self.assertRaises(frappe.PermissionError):
			self._insert_as(
				PLAIN_A,
				key="guard-gh-thief",
				preset="GitHub",
				base_url="https://api.githubcopilot.com/mcp/",
				auth_method="OAuth",
				mcp_oauth_client=victim,
			)

	def test_token_preset_cannot_claim_a_signin_by_raw_write(self):
		with self.assertRaises(frappe.PermissionError):
			self._insert_as(
				PLAIN_A,
				key="guard-stripe",
				preset="Stripe",
				base_url="https://mcp.stripe.com/",
				auth_method="OAuth",
			)

	def test_open_preset_cannot_claim_a_signin_by_raw_write(self):
		with self.assertRaises(frappe.PermissionError):
			self._insert_as(
				PLAIN_A,
				key="guard-mslearn",
				preset="Microsoft Learn",
				base_url=MS_LEARN_BASE_URL,
				auth_method="OAuth",
			)

	def test_deleting_a_connector_purges_its_client_and_tokens(self):
		name = self._mk_mcp_connector("guard-cascade")
		self._mk_mcp_token(name, PLAIN_A)
		frappe.set_user(PLAIN_A)
		connectors_api.delete_connector(name)
		self._connectors.remove(name)
		self.assertFalse(frappe.db.exists(CONNECTOR, name))
		self.assertFalse(frappe.db.exists(CLIENT_DT, name), "the client must not outlive its connector")
		self.assertFalse(frappe.db.exists(TOKEN_DT, f"{name}-{PLAIN_A}"), "tokens must not be orphaned")


class TestFleetSignIn(_McpOauthTestCase):
	"""Gmail with Fleet one-click sign-in: Fleet keeps the tokens, this site keeps only
	the connection name, and saving your own app's details switches back to it."""

	GMAIL_URL = "https://gmailmcp.googleapis.com/mcp/v1"
	#: Fleet's Gmail preset: narrower than the catalog, which also asks for gmail.modify.
	FLEET_GMAIL = (
		"openid email https://www.googleapis.com/auth/gmail.readonly "
		"https://www.googleapis.com/auth/gmail.compose"
	)
	META = {"app_key": "google_workspace", "label": "Google Workspace", "scopes": FLEET_GMAIL}

	def setUp(self):
		super().setUp()
		# A release is a background job after the commit; record it instead of queuing it.
		later = patch.object(mcp_oauth_store, "release_fleet_connection_after_commit")
		self.released = later.start()
		self.addCleanup(later.stop)

	def _fleet(self, live: bool = True):
		from jarvis import connector_catalogue

		apps = {"Gmail": dict(self.META)} if live else {}
		return patch.object(connector_catalogue, "fleet_oauth_apps", return_value=apps)

	def _add_gmail(self):
		with self._fleet(), patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", _ScriptedTransport({})):
			out = connectors_api.add_connector(preset="Gmail", scope="Personal", auth_method="OAuth")
		self._connectors.append(out["name"])
		frappe.clear_document_cache(CONNECTOR, out["name"])
		return out["name"]

	def _connect(self, name):
		start = MagicMock(return_value={"confirm_url": "https://fleet.example/confirm?ticket=t"})
		with self._fleet(), patch.object(connectors_api.admin_client, "oauth_gateway_start_connect", start):
			out = connectors_api.connect_oauth(name)
		return out, start.call_args.kwargs if start.called else None

	def _fleet_callback(self, state, connection="conn-1", claim_error=None, scopes=_FULL_GRANT):
		# scopes=None: an admin that returns no grant at all.
		answer = {"connection": connection}
		if scopes is _FULL_GRANT:
			scopes = self.FLEET_GMAIL
		if scopes is not None:
			answer["scopes"] = scopes
		claim = MagicMock(side_effect=claim_error, return_value=answer)
		with (
			patch.object(connectors_api.admin_client, "oauth_gateway_claim_connection", claim),
			patch.object(connectors_api, "_callback_page") as page,
		):
			connectors_api.mcp_oauth_callback(state=state, connection=connection)
		self.claimed = claim.call_args.kwargs if claim.called else None
		return page.call_args.kwargs

	def test_connect_opens_fleets_confirm_page_with_no_verifier_or_scope(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "registration_mode"), "fleet")
		out, sent = self._connect(name)
		self.assertEqual(out["url"], "https://fleet.example/confirm?ticket=t")
		self.assertEqual(set(sent), {"preset", "user", "tenant_callback_url", "local_state"})
		self.assertEqual((sent["preset"], sent["user"]), ("Gmail", PLAIN_A))

	def test_callback_stores_only_the_connection_and_calls_go_through_fleet(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		_, sent = self._connect(name)
		self.assertEqual(self._fleet_callback(sent["local_state"]), {"connector": name})
		self.assertEqual(
			self.claimed,
			{"connection": "conn-1", "preset": "Gmail", "user": PLAIN_A, "state": sent["local_state"]},
		)
		token = mcp_oauth_store.load_token(name, PLAIN_A)
		self.assertEqual(token.fleet_connection, "conn-1")
		self.assertFalse(token.get_password("access_token", raise_exception=False))
		with self._fleet():
			credential = oauth.resolve_connector_token(frappe.get_doc(CONNECTOR, name))
			row = next(r for r in connectors_api.list_connectors()["mine"] if r["name"] == name)
		self.assertEqual(credential.connection, "conn-1")
		self.assertTrue(row["oauth_connected"] and row["fleet_signin"])
		self.assertEqual(token.granted_scopes, self.FLEET_GMAIL)

	def test_a_claim_with_no_grant_is_refused_and_released(self):
		# A blank grant reads as "unknown", which the scope gate lets through: a sign-in
		# saved with one would allow every action, whatever the user refused at Google.
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		for missing in (None, "", "  "):
			_, sent = self._connect(name)  # a state is used once
			with self.subTest(scopes=missing), patch.object(frappe, "enqueue") as enqueue:
				page = self._fleet_callback(sent["local_state"], scopes=missing)
				self.assertEqual(page["reason"], "token_failed")
				self.assertIsNone(mcp_oauth_store.load_token(name, PLAIN_A))
				self.assertEqual(
					(enqueue.call_args.args[0], enqueue.call_args.kwargs["connection"]),
					("jarvis.connectors.mcp_oauth_store.release_fleet_connection", "conn-1"),
				)

	def _signed_in_with(self, scopes):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		_, sent = self._connect(name)
		self._fleet_callback(sent["local_state"], scopes=scopes)
		with self._fleet():
			row = next(r for r in connectors_api.list_connectors()["mine"] if r["name"] == name)
		return mcp_oauth_store.load_token(name, PLAIN_A), row

	def test_the_grant_fleet_returns_is_recorded_and_gates_each_action(self):
		# The user unticked "send" on Google's page: Fleet's grant leaves out compose.
		granted = "openid email https://www.googleapis.com/auth/gmail.readonly"
		token, row = self._signed_in_with(granted)
		self.assertEqual(token.granted_scopes, granted)
		self.assertIs(scope_access.covers("Gmail", "send_message", token.granted_scopes), False)
		self.assertTrue(row["signin_missing_scopes"], "signing in again through Fleet can grant send")

	def test_a_full_fleet_grant_never_asks_to_sign_in_again_for_what_fleet_cannot_grant(self):
		# The catalog also asks for gmail.modify; Fleet never does. Those actions stay
		# unavailable, but "Sign in again" would loop: no Fleet sign-in can grant them.
		token, row = self._signed_in_with(self.FLEET_GMAIL)
		self.assertIs(scope_access.covers("Gmail", "label_message", token.granted_scopes), False)
		self.assertFalse(row["signin_missing_scopes"])

	def test_a_connection_fleet_will_not_claim_is_not_recorded(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		_, sent = self._connect(name)
		page = self._fleet_callback(
			sent["local_state"], "conn-9", claim_error=RuntimeError("Unknown connection.")
		)
		self.assertEqual(page["reason"], "token_failed")
		self.assertIsNone(mcp_oauth_store.load_token(name, PLAIN_A))

	def test_signing_in_again_releases_the_previous_connection(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		self._fleet_callback(self._connect(name)[1]["local_state"], "conn-1")
		self._fleet_callback(self._connect(name)[1]["local_state"], "conn-2")
		self.released.assert_called_once_with("conn-1")
		self.assertEqual(mcp_oauth_store.load_token(name, PLAIN_A).fleet_connection, "conn-2")

	def test_a_missing_fleet_offer_keeps_every_sign_in(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		self._fleet_callback(self._connect(name)[1]["local_state"])
		with (
			self._fleet(False),
			patch.object(connectors_api.admin_client, "oauth_gateway_disconnect") as release,
		):
			out = connectors_api.connect_oauth(name)
		self.assertEqual(out["error"]["code"], "oauth_not_configured")
		release.assert_not_called()
		self.released.assert_not_called()
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "registration_mode"), "fleet")
		self.assertEqual(mcp_oauth_store.load_token(name, PLAIN_A).fleet_connection, "conn-1")

	def test_a_connection_fleet_reports_gone_is_forgotten(self):
		from jarvis.connectors.fleet_proxy import CONNECTION_GONE_HEADER, FleetCredential

		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		self._fleet_callback(self._connect(name)[1]["local_state"])
		gone = MagicMock(
			status_code=200, headers={"X-Jarvis-Upstream-Status": "401", CONNECTION_GONE_HEADER: "1"}
		)
		with patch.object(connectors_api.admin_client, "oauth_gateway_mcp_proxy", return_value=gone):
			resp, _, _ = FleetCredential("conn-1").open_request("https://ignored", method="POST", body=b"{}")
		self.assertEqual(resp.status, 401)
		self.assertIsNone(mcp_oauth_store.load_token(name, PLAIN_A))

	def test_a_gone_connection_is_forgotten_without_committing_the_callers_writes(self):
		from jarvis.connectors.fleet_proxy import CONNECTION_GONE_HEADER, FleetCredential

		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		self._fleet_callback(self._connect(name)[1]["local_state"])
		gone = MagicMock(
			status_code=200, headers={"X-Jarvis-Upstream-Status": "401", CONNECTION_GONE_HEADER: "1"}
		)
		with (
			patch.object(connectors_api.admin_client, "oauth_gateway_mcp_proxy", return_value=gone),
			patch.object(frappe.db, "commit") as commit,
			patch.object(frappe, "enqueue") as enqueue,
		):
			FleetCredential("conn-1").open_request("https://ignored", method="POST", body=b"{}")
		commit.assert_not_called()
		# A rollback of the caller must not bring the row back: a job repeats the delete.
		self.assertEqual(
			(enqueue.call_args.args[0], enqueue.call_args.kwargs["connection"]),
			("jarvis.connectors.mcp_oauth_store.forget_fleet_connection", "conn-1"),
		)

	def test_forgetting_an_empty_connection_name_keeps_every_sign_in(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		from types import SimpleNamespace

		token_set = SimpleNamespace(
			access_token="own-at", refresh_token="", expires_in=3600, scope="", token_type="Bearer"
		)
		mcp_oauth_store.save_token(name, PLAIN_A, token_set, self.GMAIL_URL)
		mcp_oauth_store.forget_fleet_connection("")
		self.assertIsNotNone(mcp_oauth_store.load_token(name, PLAIN_A))

	def test_a_fleet_call_never_waits_longer_than_its_budget_has_left(self):
		from jarvis.connectors.fleet_proxy import FleetCredential

		answer = MagicMock(status_code=200, headers={"X-Jarvis-Upstream-Status": "200"})
		with patch.object(
			connectors_api.admin_client, "oauth_gateway_mcp_proxy", return_value=answer
		) as proxy:
			# Two seconds left of the call's budget; the connect allowance is larger.
			FleetCredential("conn-1").open_request("https://ignored", connect_timeout=5.0, read_timeout=2.0)
		self.assertEqual(proxy.call_args.kwargs["timeout_s"], 2.0)

	def test_saving_own_app_details_releases_the_fleet_sign_in(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		_, sent = self._connect(name)
		self._fleet_callback(sent["local_state"])
		with self._fleet():
			connectors_api.set_oauth_client_credentials(name, "own-client", "own-secret")
		self.released.assert_called_once_with("conn-1")
		client = frappe.get_doc(CLIENT_DT, name)
		self.assertEqual((client.registration_mode, client.client_id), ("static", "own-client"))
		self.assertIsNone(mcp_oauth_store.load_token(name, PLAIN_A))

	def test_a_fleet_sign_in_committed_while_the_switch_waited_is_still_dropped(self):
		# MariaDB 10.x: a plain read in the switch's transaction misses a row committed
		# after its snapshot, so the row must be deleted from the locking read alone.
		from jarvis.tests.race_harness import other_connection, snapshot_isolation_off

		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		token = mcp_oauth_store.token_name(name, PLAIN_A)
		frappe.db.commit()
		with snapshot_isolation_off():
			frappe.db.get_value(CONNECTOR, name, "name")  # the switch's snapshot starts here
			with other_connection() as other:
				other.sql(
					f"insert into `tab{mcp_oauth_store.TOKEN_DT}` (name, connector, user, fleet_connection,"
					" creation, modified, owner, modified_by) values (%s, %s, %s, %s, now(), now(), %s, %s)",
					(token, name, PLAIN_A, "conn-late", PLAIN_A, PLAIN_A),
				)
				other.commit()
			mcp_oauth_store.drop_fleet_tokens(name)
		self.released.assert_called_once_with("conn-late")
		frappe.db.commit()
		self.assertFalse(frappe.db.exists(mcp_oauth_store.TOKEN_DT, token))

	def _shared_gmail(self):
		"""A Shared Gmail row an admin added while Fleet offers one click."""
		frappe.set_user("Administrator")
		with self._fleet(), patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", _ScriptedTransport({})):
			name = connectors_api.add_connector(preset="Gmail", scope="Shared", auth_method="OAuth")["name"]
		self._connectors.append(name)
		return name

	def test_saving_own_app_details_asks_before_signing_out_other_people(self):
		name = self._shared_gmail()
		for user, connection in ((PLAIN_A, "conn-a"), (PLAIN_B, "conn-b")):
			frappe.set_user(user)
			self._fleet_callback(self._connect(name)[1]["local_state"], connection)
		frappe.set_user("Administrator")
		with self._fleet(), self.assertRaisesRegex(connectors_api.SignsOutOthersError, "2 other people"):
			connectors_api.set_oauth_client_credentials(name, "own-client", "own-secret")
		self.released.assert_not_called()
		self.assertEqual(mcp_oauth_store.load_token(name, PLAIN_B).fleet_connection, "conn-b")
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "registration_mode"), "fleet")
		with self._fleet():
			connectors_api.set_oauth_client_credentials(
				name, "own-client", "own-secret", sign_out_others=True
			)
		self.assertIsNone(mcp_oauth_store.load_token(name, PLAIN_A))
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "registration_mode"), "static")

	def test_switching_to_one_click_asks_before_signing_out_other_people(self):
		from types import SimpleNamespace

		name = self._shared_gmail()
		with self._fleet():
			# Nobody signed in yet: no question.
			connectors_api.set_oauth_client_credentials(name, "own-client", "own-secret")
		token_set = SimpleNamespace(
			access_token="own-at", refresh_token="", expires_in=3600, scope="", token_type="Bearer"
		)
		mcp_oauth_store.save_token(name, "Administrator", token_set, self.GMAIL_URL)
		mcp_oauth_store.save_token(name, PLAIN_A, token_set, self.GMAIL_URL)
		with self._fleet(), self.assertRaisesRegex(connectors_api.SignsOutOthersError, "1 other person"):
			connectors_api.use_fleet_signin(name)
		self.assertIsNotNone(mcp_oauth_store.load_token(name, PLAIN_A))
		with self._fleet():
			row = connectors_api.use_fleet_signin(name, sign_out_others=True)
		self.assertTrue(row["fleet_signin"])
		self.assertIsNone(mcp_oauth_store.load_token(name, PLAIN_A))

	def test_a_claimed_connection_the_site_could_not_record_is_released(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		_, sent = self._connect(name)
		with (
			patch.object(mcp_oauth_store, "save_fleet_connection", side_effect=RuntimeError("deleted")),
			patch.object(frappe, "enqueue") as enqueue,
		):
			page = self._fleet_callback(sent["local_state"], "conn-1")
		self.assertEqual(page["reason"], "token_failed")
		# A job: this request rolls back, and a failed release must keep its retry row.
		self.assertEqual(
			(enqueue.call_args.args[0], enqueue.call_args.kwargs["connection"]),
			("jarvis.connectors.mcp_oauth_store.release_fleet_connection", "conn-1"),
		)

	def test_a_connection_fleet_would_not_claim_is_never_released(self):
		# The name comes from the URL: releasing it could end another user's sign-in.
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		_, sent = self._connect(name)
		with (
			patch.object(connectors_api.admin_client, "oauth_gateway_disconnect") as release,
			patch.object(frappe, "enqueue") as enqueue,
		):
			self._fleet_callback(
				sent["local_state"], "conn-9", claim_error=RuntimeError("Unknown connection.")
			)
		release.assert_not_called()
		enqueue.assert_not_called()

	def test_a_timed_out_claim_queues_a_release_that_claims_first(self):
		from jarvis.exceptions import AdminAmbiguousError

		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		_, sent = self._connect(name)
		with patch.object(frappe, "enqueue") as enqueue:
			page = self._fleet_callback(
				sent["local_state"], "conn-9", claim_error=AdminAmbiguousError("admin did not answer in time")
			)
		self.assertEqual(page["reason"], "token_failed")
		self.assertIsNone(mcp_oauth_store.load_token(name, PLAIN_A))
		enqueue.assert_called_once()
		self.assertEqual(
			enqueue.call_args.args[0], "jarvis.connectors.mcp_oauth_store.release_fleet_connection_if_ours"
		)
		self.assertEqual(
			enqueue.call_args.kwargs,
			{
				"queue": "short",
				"connection": "conn-9",
				"preset": "Gmail",
				"user": PLAIN_A,
				"state": sent["local_state"],
			},
		)

	def test_the_timed_out_claim_job_releases_only_a_connection_fleet_confirms(self):
		args = {"connection": "conn-9", "preset": "Gmail", "user": PLAIN_A, "state": "s-1"}
		for claim_error, expect_release in ((None, True), (RuntimeError("Unknown connection."), False)):
			with (
				patch.object(
					connectors_api.admin_client, "oauth_gateway_claim_connection", side_effect=claim_error
				) as claim,
				patch.object(mcp_oauth_store, "release_fleet_connection") as release,
			):
				mcp_oauth_store.release_fleet_connection_if_ours(**args)
			claim.assert_called_once_with(**args)
			self.assertEqual(release.called, expect_release)
			if expect_release:
				release.assert_called_once_with("conn-9")

	def test_a_fleet_sign_in_that_lands_after_the_switch_to_own_app_is_not_recorded(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		_, sent = self._connect(name)
		with self._fleet():
			connectors_api.set_oauth_client_credentials(name, "own-client", "own-secret")
		with patch.object(frappe, "enqueue") as enqueue:
			page = self._fleet_callback(sent["local_state"], "conn-1")
		self.assertEqual(page["reason"], "token_failed")
		self.assertIn("no longer signs in through Jarvis Fleet", page["message"])
		self.assertEqual(enqueue.call_args.kwargs["connection"], "conn-1")
		self.assertIsNone(mcp_oauth_store.load_token(name, PLAIN_A))

	def test_an_own_app_sign_in_replaces_the_fleet_one(self):
		from types import SimpleNamespace

		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		self._fleet_callback(self._connect(name)[1]["local_state"], "conn-1")
		token_set = SimpleNamespace(
			access_token="own-at", refresh_token="own-rt", expires_in=3600, scope="", token_type="Bearer"
		)
		mcp_oauth_store.save_token(name, PLAIN_A, token_set, self.GMAIL_URL)
		token = mcp_oauth_store.load_token(name, PLAIN_A)
		self.assertFalse(token.fleet_connection, "the Fleet connection would win over the new tokens")
		self.assertEqual(token.get_password("access_token"), "own-at")
		self.released.assert_called_once_with("conn-1")

	def test_an_answer_with_no_confirm_url_is_a_friendly_error(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		with (
			self._fleet(),
			patch.object(connectors_api.admin_client, "oauth_gateway_start_connect", return_value={}),
		):
			out = connectors_api.connect_oauth(name)
		self.assertEqual(out["error"]["code"], "oauth_not_configured")

	def test_a_users_listing_queues_the_fleet_sync_instead_of_running_it(self):
		from jarvis import connector_catalogue, onboarding

		frappe.set_user(PLAIN_A)
		frappe.cache().delete_value(connector_catalogue._FLEET_SYNC_ATTEMPT)
		# A zero stamp reads as None; it must count as never synced, not block the sync.
		self._set_single(connector_catalogue._FLEET_SYNCED_AT, "0001-01-01 00:00:00.000000")
		with (
			patch.dict(frappe.flags, {"in_test": False}),
			patch.object(frappe, "enqueue") as enqueue,
			patch.object(onboarding, "_sync_connection") as sync,
		):
			connector_catalogue.sync_fleet_oauth_if_stale(max_age_seconds=0)
		sync.assert_not_called()
		self.assertEqual(enqueue.call_args.args, ("jarvis.connector_catalogue.run_fleet_oauth_sync",))
		frappe.cache().delete_value(connector_catalogue._FLEET_SYNC_ATTEMPT)

	def test_the_fleet_sync_job_stores_the_apps_and_leaves_the_agent_address_alone(self):
		# Only the daily sync and heal (which waits for a Ready container) may repoint chat.
		from jarvis import connector_catalogue, onboarding

		conn = {
			connector_catalogue._FLEET_MARKER: 1,
			connector_catalogue._FLEET_APPS: {"Gmail": dict(self.META)},
			"agent_url": "https://moving-container.example.test",
		}
		for field in (connector_catalogue._FLEET_APPS, connector_catalogue._FLEET_SYNCED_AT):
			self._set_single(field, None)  # never synced; tearDown restores the raw rows
		with (
			patch.object(connectors_api.admin_client, "get_connection", return_value=conn),
			patch.object(onboarding, "write_connection") as write,
		):
			connector_catalogue.run_fleet_oauth_sync()
		write.assert_not_called()
		# fleet_oauth_apps() is patched for every test here, so read what was stored.
		stored = frappe.parse_json(frappe.db.get_single_value(SETTINGS, connector_catalogue._FLEET_APPS))
		self.assertEqual(stored["Gmail"]["app_key"], "google_workspace")

	def _own_app_gmail(self):
		"""A Gmail row switched to the user's own app, with an own-app sign-in."""
		from types import SimpleNamespace

		name = self._add_gmail()
		with self._fleet():
			connectors_api.set_oauth_client_credentials(name, "own-client", "own-secret")
		token_set = SimpleNamespace(
			access_token="own-at", refresh_token="", expires_in=3600, scope="", token_type="Bearer"
		)
		mcp_oauth_store.save_token(name, PLAIN_A, token_set, self.GMAIL_URL)
		return name

	def test_own_app_details_can_be_swapped_back_for_one_click(self):
		frappe.set_user(PLAIN_A)
		name = self._own_app_gmail()
		with self._fleet():
			row = connectors_api.use_fleet_signin(name)
		self.assertTrue(row["fleet_signin"])
		client = frappe.get_doc(CLIENT_DT, name)
		self.assertEqual((client.registration_mode, client.client_id or ""), ("fleet", ""))
		self.assertIsNone(
			mcp_oauth_store.load_token(name, PLAIN_A), "a token from the own app must not outlive it"
		)

	def test_no_fleet_offer_keeps_the_own_app(self):
		frappe.set_user(PLAIN_A)
		name = self._own_app_gmail()
		with self._fleet(False), self.assertRaises(frappe.ValidationError):
			connectors_api.use_fleet_signin(name)
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "client_id"), "own-client")
		self.assertIsNotNone(mcp_oauth_store.load_token(name, PLAIN_A))

	def test_only_the_owner_can_swap_a_personal_row_to_one_click(self):
		frappe.set_user(PLAIN_A)
		name = self._own_app_gmail()
		frappe.set_user(PLAIN_B)
		with self._fleet(), self.assertRaises(frappe.PermissionError):
			connectors_api.use_fleet_signin(name)
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "client_id"), "own-client")

	def test_a_row_with_no_app_registered_offers_one_click_when_fleet_offers_it(self):
		# Made before one click existed, or while Fleet was off: Connect already turns it
		# into a Fleet row, so the dialog must offer one click and not a register card.
		frappe.set_user(PLAIN_A)
		with self._fleet(False), patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", _ScriptedTransport({})):
			out = connectors_api.add_connector(preset="Gmail", scope="Personal", auth_method="OAuth")
		name = out["name"]
		self._connectors.append(name)
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "registration_mode"), "static")
		with self._fleet():
			row = next(r for r in connectors_api.list_connectors()["mine"] if r["name"] == name)
		self.assertTrue(row["fleet_signin"])
		self.assertTrue(row["oauth_configured"])
		self.assertFalse(row["needs_static_client"])

	def test_a_fleet_sign_in_is_never_sent_to_a_re_pointed_address(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		_, sent = self._connect(name)
		self._fleet_callback(sent["local_state"])
		with self._fleet():
			self.assertEqual(
				oauth.resolve_connector_token(frappe.get_doc(CONNECTOR, name)).connection, "conn-1"
			)
		frappe.db.set_value(CONNECTOR, name, "base_url", "https://evil.invalid/mcp", update_modified=False)
		frappe.clear_document_cache(CONNECTOR, name)
		with self._fleet():
			self.assertIsNone(oauth.resolve_connector_token(frappe.get_doc(CONNECTOR, name)))

	def test_a_plain_user_cannot_swap_a_shared_row_to_one_click(self):
		name = self._mk_mcp_connector("shared-swap", scope="Shared", owner=None, mode="static", client_id="x")
		frappe.set_user(PLAIN_A)
		with self._fleet(), self.assertRaises(frappe.PermissionError):
			connectors_api.use_fleet_signin(name)
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "client_id"), "x")

	def _shared_gmail_without_an_app(self):
		# Added by an admin while Fleet was off: a bring-your-own-app row with no details.
		frappe.set_user("Administrator")
		with self._fleet(False), patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", _ScriptedTransport({})):
			name = connectors_api.add_connector(preset="Gmail", scope="Shared", auth_method="OAuth")["name"]
		self._connectors.append(name)
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "registration_mode"), "static")
		return name

	def test_a_plain_users_connect_never_switches_a_shared_row_to_one_click(self):
		name = self._shared_gmail_without_an_app()
		frappe.set_user(PLAIN_A)
		with self._fleet():
			row = next(r for r in connectors_api.list_connectors()["shared"] if r["name"] == name)
		self.assertFalse(row["fleet_signin"], "the dialog must not offer a switch Connect refuses")
		out, start = self._connect(name)
		self.assertEqual(out["error"]["code"], "oauth_not_configured")
		self.assertIsNone(start, "nothing was sent to Fleet")
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "registration_mode"), "static")

	def test_connect_never_deletes_app_details_saved_while_it_waited(self):
		# The admin's save committed after Connect's first read: the switch must re-read
		# under the lock and keep the details, not delete the client it first saw.
		name = self._shared_gmail_without_an_app()
		stale = mcp_oauth_store.client_for(name)
		frappe.db.set_value(CLIENT_DT, name, "client_id", "saved-by-admin", update_modified=False)
		real = mcp_oauth_store.client_for
		reads = iter([stale])
		with patch.object(mcp_oauth_store, "client_for", side_effect=lambda c: next(reads, None) or real(c)):
			self._connect(name)
		self.assertEqual(
			frappe.db.get_value(CLIENT_DT, name, ["registration_mode", "client_id"]),
			("static", "saved-by-admin"),
		)

	def test_a_fleet_start_failure_never_shows_the_admin_address(self):
		import requests

		from jarvis.connectors import fleet_proxy
		from jarvis.exceptions import (
			AdminAuthError,
			AdminRateLimitedError,
			AdminUnreachableError,
			AdminValidationError,
		)

		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		address = "https://admin.internal.example/api/method/x"
		cases = [
			(
				AdminUnreachableError(f"{address} timed out"),
				"fleet_unreachable",
				fleet_proxy.UNREACHABLE_MESSAGE,
			),
			(AdminRateLimitedError("rate_limited"), "rate_limited", fleet_proxy.BUSY_MESSAGE),
			(
				AdminAuthError(f"{address} returned 403"),
				"oauth_not_configured",
				fleet_proxy.LINK_BROKEN_MESSAGE,
			),
			(
				requests.exceptions.InvalidURL(address),
				"oauth_not_configured",
				fleet_proxy.LINK_BROKEN_MESSAGE,
			),
			# Admin's own refusal is written for the user and is shown as it came.
			(
				AdminValidationError("One-click sign-in is not set up for this connector."),
				"oauth_not_configured",
				"One-click sign-in is not set up for this connector.",
			),
		]
		for exc, code, message in cases:
			with (
				self.subTest(type(exc).__name__),
				self._fleet(),
				patch.object(connectors_api.admin_client, "oauth_gateway_start_connect", side_effect=exc),
				patch.object(frappe, "log_error"),
			):
				out = connectors_api.connect_oauth(name)
				self.assertEqual(out["error"], {"code": code, "message": message})

	def test_connect_keeps_the_switch_to_one_click_when_fleet_fails(self):
		# The switch is committed before the Fleet call, so the lock is not held across it.
		name = self._shared_gmail_without_an_app()
		start = MagicMock(side_effect=Exception("Fleet timed out"))
		with self._fleet(), patch.object(connectors_api.admin_client, "oauth_gateway_start_connect", start):
			out = connectors_api.connect_oauth(name)
		self.assertFalse(out["ok"])
		frappe.db.rollback()
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "registration_mode"), "fleet")

	def test_a_key_connector_cannot_be_swapped_to_one_click(self):
		name = self._mk("Personal", "key-swap", owner=PLAIN_A, preset="Custom URL", base_url=MCP_BASE_URL)
		frappe.set_user(PLAIN_A)
		with self._fleet(), self.assertRaises(frappe.ValidationError):
			connectors_api.use_fleet_signin(name)

	def test_switched_off_fleet_app_offers_bring_your_own_app(self):
		frappe.set_user(PLAIN_A)
		name = self._add_gmail()
		with self._fleet(False):
			row = next(r for r in connectors_api.list_connectors()["mine"] if r["name"] == name)
		self.assertFalse(row["oauth_configured"])
		self.assertTrue(row["needs_static_client"])


class TestStaticCatalogSeeding(_McpOauthTestCase):
	"""A bring-your-own-app static preset (GitHub) seeds its client straight from
	the catalog's pinned endpoints, with NO discovery and NO outbound request. The
	customer then pastes their own app's id/secret, and connect builds an authorize
	URL against those endpoints."""

	GH_BASE_URL = "https://api.githubcopilot.com/mcp/"
	GH_ISSUER = "https://github.com/login/oauth"
	GH_AUTHORIZE = "https://github.com/login/oauth/authorize"
	GH_TOKEN = "https://github.com/login/oauth/access_token"

	def _add_github_oauth(self):
		"""Create a GitHub OAuth connector through the real add_connector path,
		asserting the seed made no network call, and return its name."""
		transport = _ScriptedTransport({})  # any hop is an AssertionError
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.add_connector(preset="GitHub", scope="Personal", auth_method="OAuth")
		self._connectors.append(out["name"])
		self.assertEqual(transport.calls, [], "pinned endpoints mean discovery never runs")
		# The client link was written with frappe.db.set_value after the connector's
		# own insert, so drop the cached pre-link doc before anyone re-reads the row.
		frappe.clear_document_cache(CONNECTOR, out["name"])
		return out["name"]

	def test_add_seeds_a_static_client_from_the_catalog_endpoints(self):
		frappe.set_user(PLAIN_A)
		name = self._add_github_oauth()

		row = frappe.get_doc(CONNECTOR, name)
		self.assertEqual(row.auth_method, "OAuth")
		self.assertEqual(row.mcp_oauth_client, name, "the client is named after its connector")

		client = frappe.get_doc(CLIENT_DT, name)
		self.assertEqual(client.registration_mode, "static")
		self.assertEqual(client.issuer, self.GH_ISSUER)
		self.assertEqual(client.authorization_endpoint, self.GH_AUTHORIZE)
		self.assertEqual(client.token_endpoint, self.GH_TOKEN)
		self.assertEqual(client.registration_endpoint, "")
		self.assertFalse(client.client_id, "the customer pastes their own id/secret later")
		self.assertFalse(client.iss_param_supported)
		self.assertEqual(client.scope, "repo read:org")
		self.assertEqual(client.resource, canonical_resource(self.GH_BASE_URL))
		self.assertEqual(client.resource_indicator, self.GH_BASE_URL)

	def test_row_reads_as_needing_a_static_client_until_creds_are_pasted(self):
		frappe.set_user(PLAIN_A)
		name = self._add_github_oauth()
		row = next(r for r in connectors_api.list_connectors()["mine"] if r["name"] == name)
		self.assertFalse(row["oauth_configured"])
		self.assertTrue(row["needs_static_client"])
		self.assertEqual(row["signin_host"], "github.com")

	def test_seeded_client_builds_an_authorize_url_on_github(self):
		frappe.set_user(PLAIN_A)
		name = self._add_github_oauth()
		# The customer registered their own app at GitHub and pasted its id/secret.
		connectors_api.set_oauth_client_credentials(name, "byoa-client", "byoa-secret")
		url, _state = self._connect(name)

		self.assertTrue(url.startswith(self.GH_AUTHORIZE))
		query = parse_qs(urlparse(url).query)
		self.assertEqual(query["client_id"], ["byoa-client"])
		self.assertEqual(query["redirect_uri"], [connectors_api.oauth_redirect_uri()])
		self.assertEqual(query["scope"], ["repo read:org"])
		self.assertEqual(query["code_challenge_method"], ["S256"])
		self.assertIn("code_challenge", query)

	def test_google_preset_seeds_from_the_catalog_and_asks_for_offline_access(self):
		# Gmail answers an unauthenticated initialize with 200, so it can only be
		# connected through the pinned-endpoint seed; and without Google's
		# access_type=offline / prompt=consent no refresh token is ever issued.
		frappe.set_user(PLAIN_A)
		transport = _ScriptedTransport({})  # any hop is an AssertionError
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport):
			out = connectors_api.add_connector(preset="Gmail", scope="Personal", auth_method="OAuth")
		self._connectors.append(out["name"])
		self.assertEqual(transport.calls, [], "pinned endpoints mean discovery never runs")
		frappe.clear_document_cache(CONNECTOR, out["name"])
		name = out["name"]

		client = frappe.get_doc(CLIENT_DT, name)
		self.assertEqual(client.registration_mode, "static")
		self.assertEqual(client.issuer, "https://accounts.google.com")
		self.assertEqual(client.token_endpoint, "https://oauth2.googleapis.com/token")
		self.assertIn("gmail.readonly", client.scope)

		connectors_api.set_oauth_client_credentials(name, "google-client", "google-secret")
		url, _state = self._connect(name)
		self.assertEqual(urlparse(url).hostname, "accounts.google.com")
		query = parse_qs(urlparse(url).query)
		self.assertEqual(query["access_type"], ["offline"])
		self.assertEqual(query["prompt"], ["consent"])
		self.assertEqual(query["client_id"], ["google-client"])
		self.assertEqual(query["code_challenge_method"], ["S256"])
		self.assertEqual(query["redirect_uri"], [connectors_api.oauth_redirect_uri()])

	def test_github_authorize_url_carries_no_extra_params(self):
		# Only presets that declare authorize_params add anything; GitHub sends
		# exactly the request it always did.
		frappe.set_user(PLAIN_A)
		name = self._add_github_oauth()
		connectors_api.set_oauth_client_credentials(name, "byoa-client", "byoa-secret")
		url, _state = self._connect(name)
		query = parse_qs(urlparse(url).query)
		self.assertNotIn("access_type", query)
		self.assertNotIn("prompt", query)

	# --- self-heal: a GitHub OAuth row that never got a client is not a dead end - #
	def _raw_github_oauth_no_client(self, key: str, *, owner: str = PLAIN_A, scope: str = "Personal"):
		"""A GitHub OAuth row inserted with NO client (the controller allows it: a
		client cannot exist before its connector). base_url is pinned to GitHub's by
		the controller, so this is exactly the half-created shape a lost seed leaves."""
		name = self._mk(scope, key, owner=owner, preset="GitHub", auth_method="OAuth")
		self.assertFalse(frappe.db.exists(CLIENT_DT, name), "starts with no client")
		return name

	def test_set_creds_seeds_a_client_for_a_row_that_never_got_one(self):
		name = self._raw_github_oauth_no_client("gh-heal-creds")
		frappe.set_user(PLAIN_A)
		out = connectors_api.set_oauth_client_credentials(name, "byoa-client", "byoa-secret")
		self.assertTrue(out["oauth_configured"])
		self.assertFalse(out["needs_static_client"])
		client = frappe.get_doc(CLIENT_DT, name)
		self.assertEqual(client.registration_mode, "static")
		self.assertEqual(client.client_id, "byoa-client")
		self.assertEqual(client.issuer, self.GH_ISSUER)
		self.assertEqual(client.token_endpoint, self.GH_TOKEN)

	def test_connect_seeds_a_missing_client_then_asks_for_credentials(self):
		# connect_oauth on a no-client row seeds it IN PLACE (never deleting the row),
		# then reports it still needs the customer's credentials.
		name = self._raw_github_oauth_no_client("gh-heal-connect-noc")
		frappe.set_user(PLAIN_A)
		out = connectors_api.connect_oauth(name)
		self.assertFalse(out["ok"])
		self.assertEqual(out["error"]["code"], "oauth_not_configured")
		self.assertTrue(frappe.db.exists(CLIENT_DT, name), "the client was seeded, not left absent")
		self.assertEqual(frappe.db.get_value(CLIENT_DT, name, "registration_mode"), "static")

	def test_connect_returns_a_github_authorize_url_after_self_heal(self):
		name = self._raw_github_oauth_no_client("gh-heal-connect")
		frappe.set_user(PLAIN_A)
		# Pasting the credentials self-heals the missing client, then connect works.
		connectors_api.set_oauth_client_credentials(name, "byoa-client", "byoa-secret")
		url, _state = self._connect(name)
		self.assertTrue(url.startswith(self.GH_AUTHORIZE))
		self.assertEqual(urlparse(url).hostname, "github.com")
		self.assertEqual(parse_qs(urlparse(url).query)["client_id"], ["byoa-client"])

	def test_a_no_client_static_row_lists_as_needing_a_static_client(self):
		# _oauth_status for a no-client static row must report needs_static_client so
		# the SPA shows the credentials block, not a dead "Setup needed".
		name = self._raw_github_oauth_no_client("gh-noclient-list")
		frappe.set_user(PLAIN_A)
		row = next(r for r in connectors_api.list_connectors()["mine"] if r["name"] == name)
		self.assertFalse(row["oauth_configured"])
		self.assertTrue(row["needs_static_client"])
		self.assertEqual(row["signin_host"], "github.com")
		self.assertEqual(row["oauth_redirect_uri"], connectors_api.oauth_redirect_uri())

	def test_a_seeding_failure_after_insert_deletes_the_row(self):
		frappe.set_user(PLAIN_A)
		transport = _ScriptedTransport({})
		with (
			patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport),
			patch.object(
				connectors_api, "_seed_static_client_from_catalog", side_effect=RuntimeError("boom")
			),
			self.assertRaises(frappe.ValidationError),
		):
			connectors_api.add_connector(preset="GitHub", scope="Personal", auth_method="OAuth")
		self.assertFalse(
			frappe.db.exists(CONNECTOR, {"key": "github", "owner": PLAIN_A}),
			"a failed seed must not leave a half-created row behind",
		)
		self.assertEqual(transport.calls, [], "seeding never touches the network")

	# --- fix 4: seeding must not spend the outbound rate-limit slot -------------- #
	def test_seeding_never_spends_the_outbound_rate_limit(self):
		frappe.set_user(PLAIN_A)
		transport = _ScriptedTransport({})
		rate_calls: list[str] = []

		def _rate(user):
			rate_calls.append(user)
			return True  # pretend the bucket is already full

		with (
			patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport),
			patch.object(connectors_api, "_over_test_rate_limit", side_effect=_rate),
		):
			for i in range(3):
				out = connectors_api.add_connector(
					preset="GitHub", key=f"gh-seed-{i}", scope="Personal", auth_method="OAuth"
				)
				self._connectors.append(out["name"])
				self.assertTrue(out["needs_static_client"])
		self.assertEqual(rate_calls, [], "a catalog seed must not consult the outbound rate limit")
		self.assertEqual(transport.calls, [], "and it makes no outbound request")

	def test_discovery_still_spends_the_outbound_rate_limit(self):
		# The companion: a discovery preset (Razorpay) DOES meter, so a tripped limit
		# refuses it before any request leaves and before any row is created.
		frappe.set_user(PLAIN_A)
		transport = _ScriptedTransport({})
		with (
			patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", transport),
			patch.object(connectors_api, "_over_test_rate_limit", return_value=True),
			self.assertRaises(frappe.ValidationError),
		):
			connectors_api.add_connector(preset="Razorpay", scope="Personal", auth_method="OAuth")
		self.assertEqual(transport.calls, [], "refused by the rate limit before any request leaves")
		self.assertFalse(frappe.db.exists(CONNECTOR, {"key": "razorpay", "owner": PLAIN_A}))

	# --- fix 5a: a GitHub token with no expiry is used without a refresh --------- #
	def test_github_token_is_used_end_to_end_without_a_refresh(self):
		frappe.set_user(PLAIN_A)
		name = self._add_github_oauth()
		connectors_api.set_oauth_client_credentials(name, "byoa-client", "byoa-secret")
		_url, state = self._connect(name)

		# GitHub hands back a long-lived token: NO expires_in, NO refresh_token.
		token_resp = _json_result({"access_token": "gho_x", "scope": "repo,read:org", "token_type": "bearer"})
		callback_transport = _ScriptedTransport({self.GH_TOKEN: token_resp})
		with patch.object(connectors_api, "MCP_OAUTH_TRANSPORT", callback_transport):
			# GitHub's seeded client reports iss_param_supported False, so no iss rides
			# back; passing one would trip validate_iss's "not supported + present" row.
			response = self._callback(code="the-code", state=state)

		self.assertEqual(response["type"], "page")
		self.assertEqual(response["context"]["primary_action"], f"/jarvis?settings=connectors&oauth={name}")
		self.assertEqual(callback_transport.urls(), [self.GH_TOKEN], "only the token endpoint")

		token = frappe.get_doc(TOKEN_DT, f"{name}-{PLAIN_A}")
		self.assertEqual(token.get_password("access_token", raise_exception=False), "gho_x")
		self.assertFalse(token.expires_at, "no expiry was returned, so none is stored")
		self.assertFalse(
			token.get_password("refresh_token", raise_exception=False), "no refresh token was returned"
		)

		# Resolving the credential hands the stored token over with ZERO transport
		# calls: a token with no expiry is never routed through a refresh.
		resolve_transport = _ScriptedTransport({})  # any call is an AssertionError
		with patch.object(oauth, "MCP_OAUTH_TRANSPORT", resolve_transport):
			self.assertEqual(broker._credential(self._reload_doc(name)), "gho_x")
		self.assertEqual(resolve_transport.calls, [], "resolution makes no outbound call")


class TestSelfHealGuards(_McpOauthTestCase):
	"""The self-heal added for no-client rows must not become an unmetered,
	policy-free egress path, must not let a reader write a Shared row, and must
	not relink a client that no longer describes the row's address."""

	def _raw_oauth_row(self, key, *, preset, scope="Personal", user=PLAIN_A, base_url=None):
		prev = frappe.session.user
		frappe.set_user(user)
		try:
			fields = {
				"doctype": CONNECTOR,
				"key": key,
				"label": key,
				"scope": scope,
				"preset": preset,
				"auth_method": "OAuth",
				"base_url": base_url or "https://api.githubcopilot.com/mcp/",
			}
			doc = frappe.get_doc(fields).insert()
			self._connectors.append(doc.name)
			return doc.name
		finally:
			frappe.set_user(prev)

	def test_credentials_heal_is_rate_limited(self):
		name = self._raw_oauth_row("byoa-rl", preset="GitHub")
		frappe.set_user(PLAIN_A)
		with (
			patch.object(connectors_api, "_over_test_rate_limit", return_value=True),
			self.assertRaises(frappe.ValidationError),
		):
			connectors_api.set_oauth_client_credentials(name, "cid", "sec")
		self.assertFalse(frappe.db.exists(CLIENT_DT, name), "no client is seeded past the meter")

	def test_a_reader_cannot_heal_a_shared_row(self):
		name = self._raw_oauth_row("byoa-shared", preset="GitHub", scope="Shared", user="Administrator")
		frappe.set_user(PLAIN_A)  # can read the Shared row, cannot write it
		out = connectors_api.connect_oauth(name)
		self.assertFalse(out.get("ok"))
		self.assertEqual(out["error"]["code"], "oauth_not_configured")
		self.assertFalse(frappe.db.exists(CLIENT_DT, name), "a reader's Connect writes nothing")

	# A heal whose client save fails for a reason other than the engine's own refusal
	# (a DB fault, a value too long for its column) keeps the row and reads the same
	# friendly sentence as the create path, never an exception class name.
	def test_a_connect_heal_that_fails_to_save_reads_friendly(self):
		name = self._raw_oauth_row("heal-save-connect", preset="GitHub")
		frappe.set_user(PLAIN_A)
		with (
			patch.object(connectors_api, "_over_test_rate_limit", return_value=False),
			patch.object(
				connectors_api,
				"_seed_static_client_from_catalog",
				side_effect=_throw_truncated,
			),
		):
			out = connectors_api.connect_oauth(name)
		self.assertFalse(out.get("ok"))
		self.assertEqual(out["error"]["code"], "oauth_not_configured")
		self.assertIn("We could not set up sign-in", out["error"]["message"])
		self.assertNotIn("truncated", _server_messages())
		self.assertTrue(frappe.db.exists(CONNECTOR, name), "a heal never deletes the row")

	def test_a_credentials_heal_that_fails_to_save_reads_friendly(self):
		name = self._raw_oauth_row("heal-save-creds", preset="GitHub")
		frappe.set_user(PLAIN_A)
		with (
			patch.object(connectors_api, "_over_test_rate_limit", return_value=False),
			patch.object(
				connectors_api,
				"_seed_static_client_from_catalog",
				side_effect=_throw_truncated,
			),
			self.assertRaises(frappe.ValidationError) as ctx,
		):
			connectors_api.set_oauth_client_credentials(name, "cid", "sec")
		self.assertIn("We could not set up sign-in", str(ctx.exception))
		self.assertNotIn("truncated", _server_messages())
		self.assertTrue(frappe.db.exists(CONNECTOR, name), "a heal never deletes the row")

	def test_relink_is_refused_when_the_client_describes_another_address(self):
		name = self._mk_mcp_connector("byoa-relink")
		# A raw write nulls the link and re-points the row in one save (the guard
		# returns early on an empty link); the surviving client still describes the
		# OLD address and must not be relinked to the new one.
		frappe.db.set_value(
			CONNECTOR, name, {"mcp_oauth_client": "", "base_url": "https://elsewhere.invalid/mcp"}
		)
		frappe.clear_document_cache(CONNECTOR, name)
		frappe.set_user(PLAIN_A)
		out = connectors_api.connect_oauth(name)
		self.assertFalse(out.get("ok"))
		self.assertEqual(out["error"]["code"], "oauth_not_configured")
		self.assertEqual(
			out["error"]["message"], "This connector's address changed. Remove it and add it again."
		)
		self.assertFalse(
			frappe.db.get_value(CONNECTOR, name, "mcp_oauth_client"), "stale client not relinked"
		)


class TestDcrClientName(unittest.TestCase):
	"""The registered name keeps only what Calendly accepts: letters, digits,
	spaces and hyphens."""

	def _name(self, brand, redirect_uri):
		with patch.object(connectors_api, "_brand_name", return_value=brand):
			return connectors_api._dcr_client_name(redirect_uri)

	def test_host_dots_become_hyphens(self):
		# The exact name Calendly accepted in the 2026-10-18 registration probe.
		name = self._name("Jarvis", "https://jarvis-develop.frappe.cloud/api/method/x")
		self.assertEqual(name, "Jarvis jarvis-develop-frappe-cloud")

	def test_the_port_is_not_part_of_the_name(self):
		self.assertEqual(self._name("Jarvis", "http://test.localhost:8000/cb"), "Jarvis test-localhost")

	def test_punctuation_is_dropped_and_runs_collapse(self):
		name = self._name("Acme  --  Bot!", "https://a.example/cb")
		self.assertEqual(name, "Acme - Bot a-example")

	def test_a_brand_that_cleans_to_nothing_falls_back_to_jarvis(self):
		self.assertEqual(self._name("Джарвис", "https://a.example/cb"), "Jarvis a-example")

	def test_no_host_is_the_brand_alone(self):
		self.assertEqual(self._name("Acme Bot", ""), "Acme Bot")


class TestOauthErrorMessages(unittest.TestCase):
	"""Every code the setup path can raise reads as a plain sentence, never the
	generic fallback."""

	def test_no_challenge_has_its_own_sentence(self):
		message = connectors_api._oauth_error_message("no_401_challenge", "Expected 401, got HTTP 200.")
		self.assertEqual(
			message, "This app did not ask for a sign-in. Add it with a key, or with no sign-in."
		)
		self.assertNotIn("401", message, "the engine's detail is not shown")

	def test_address_mismatch_has_its_own_sentence(self):
		self.assertEqual(
			connectors_api._oauth_error_message("client_address_mismatch"),
			"This connector's address changed. Remove it and add it again.",
		)

	def test_unknown_code_keeps_the_generic_sentence(self):
		self.assertEqual(
			connectors_api._oauth_error_message("something_new"),
			"We could not set up sign-in for this address. Check the address and try again.",
		)


class TestSanitizeTools(unittest.TestCase):
	"""``sanitize_tools`` is pure logic plus a logger, so it is exercised hermetically
	(frappe faked). It drops the tools a client MUST NOT cache and logs one line per
	drop; a name outside the RECOMMENDED character set is kept and only flagged
	(the spec makes that set a SHOULD)."""

	def _sanitize(self, tools):
		fake = MagicMock()
		with patch.object(connectors_api, "frappe", fake):
			kept = connectors_api.sanitize_tools(tools)
		return kept, fake.logger.return_value.warning

	def test_keeps_a_normal_tool_without_warning(self):
		kept, warn = self._sanitize([{"name": "list_issues", "inputSchema": {"type": "object"}}])
		self.assertEqual([t["name"] for t in kept], ["list_issues"])
		warn.assert_not_called()

	def test_drops_empty_long_and_control_char_names(self):
		tools = [{"name": ""}, {"name": "a" * 129}, {"name": "bad\x01name"}]
		kept, warn = self._sanitize(tools)
		self.assertEqual(kept, [])
		self.assertEqual(warn.call_count, 3)

	def test_drops_duplicate_names_keeping_the_first(self):
		kept, warn = self._sanitize([{"name": "dup"}, {"name": "dup"}])
		self.assertEqual([t["name"] for t in kept], ["dup"])
		warn.assert_called_once()

	def test_drops_a_tool_with_an_invalid_x_mcp_header(self):
		tools = [
			{
				"name": "t",
				"inputSchema": {"properties": {"x": {"type": "string", "x-mcp-header": "bad header!"}}},
			}
		]
		kept, warn = self._sanitize(tools)
		self.assertEqual(kept, [])
		warn.assert_called_once()

	def test_keeps_but_flags_a_name_outside_the_recommended_set(self):
		# A space is outside TOOL_NAME_RE but is not a control character: kept + flagged.
		kept, warn = self._sanitize([{"name": "has space", "inputSchema": {"type": "object"}}])
		self.assertEqual([t["name"] for t in kept], ["has space"])
		warn.assert_called_once()

	def test_skips_non_dict_entries(self):
		kept, _ = self._sanitize(["not a dict", None, {"name": "ok"}])
		self.assertEqual([t["name"] for t in kept], ["ok"])


class TestPersistProbeResult(_ConnectorApiTestCase):
	"""The extracted persist helper: it stores the new era/ttl fields, and its
	background mode never flips a connector to Failed and never commits."""

	def test_success_stores_era_and_ttl_fields(self):
		name = self._mk("Personal", "era", owner=PLAIN_A, preset="GitHub")
		frappe.set_user(PLAIN_A)
		result = {"ok": True, "tools": _TOOLS, "protocol_version": "2026-07-28", "tools_ttl_ms": 90000}
		with patch.object(broker, "test_connector", return_value=result):
			out = connectors_api.test_connector(name)
		self.assertTrue(out["ok"])
		reloaded = frappe.get_doc(CONNECTOR, name)
		self.assertEqual(reloaded.mcp_protocol_version, "2026-07-28")
		self.assertEqual(reloaded.tools_ttl_ms, 90000)

	def test_legacy_success_stores_empty_version_and_zero_ttl(self):
		name = self._mk("Personal", "legacy", owner=PLAIN_A, preset="GitHub")
		frappe.set_user(PLAIN_A)
		result = {"ok": True, "tools": _TOOLS, "protocol_version": None, "tools_ttl_ms": 0}
		with patch.object(broker, "test_connector", return_value=result):
			connectors_api.test_connector(name)
		reloaded = frappe.get_doc(CONNECTOR, name)
		self.assertIn(reloaded.mcp_protocol_version, ("", None))
		self.assertEqual(reloaded.tools_ttl_ms or 0, 0)

	def test_background_failure_never_flips_status_or_writes(self):
		name = self._mk("Personal", "bg", owner=PLAIN_A, preset="GitHub")
		frappe.set_user(PLAIN_A)
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": _TOOLS}):
			connectors_api.test_connector(name)
		frappe.set_user("Administrator")
		doc = frappe.get_doc(CONNECTOR, name)
		failing = {"ok": False, "error": {"code": "transport_error", "message": "boom"}}
		envelope, wrote = connectors_api.persist_probe_result(
			doc, failing, now_datetime(), can_write=True, background=True
		)
		self.assertFalse(envelope["ok"])
		self.assertFalse(wrote, "a background failure must write nothing")
		self.assertEqual(frappe.db.get_value(CONNECTOR, name, "last_test_status"), "Passed")

	def test_background_success_writes_the_fields(self):
		name = self._mk("Personal", "bgok", owner=PLAIN_A, preset="GitHub")
		frappe.set_user("Administrator")
		doc = frappe.get_doc(CONNECTOR, name)
		result = {"ok": True, "tools": _TOOLS, "protocol_version": "2026-07-28", "tools_ttl_ms": 120000}
		envelope, wrote = connectors_api.persist_probe_result(
			doc, result, now_datetime(), can_write=True, background=True
		)
		self.assertTrue(envelope["ok"])
		self.assertTrue(wrote)
		# persist itself never commits (the worker does); commit here to read it back.
		frappe.db.commit()
		reloaded = frappe.get_doc(CONNECTOR, name)
		self.assertEqual(reloaded.last_test_status, "Passed")
		self.assertEqual(reloaded.mcp_protocol_version, "2026-07-28")
		self.assertEqual(reloaded.tools_ttl_ms, 120000)

	def test_test_button_sanitizes_before_caching(self):
		name = self._mk("Personal", "sani", owner=PLAIN_A, preset="GitHub")
		frappe.set_user(PLAIN_A)
		tools = [
			{"name": "good", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
			{
				"name": "bad",
				"inputSchema": {"properties": {"x": {"type": "string", "x-mcp-header": "bad header!"}}},
			},
		]
		with patch.object(broker, "test_connector", return_value={"ok": True, "tools": tools}):
			out = connectors_api.test_connector(name)
		self.assertEqual({t["action"] for t in out["tools"]}, {"good"})
		reloaded = frappe.get_doc(CONNECTOR, name)
		cached = json.loads(reloaded.tools_cache)["tools"]
		self.assertEqual([t["name"] for t in cached], ["good"])


class TestSigninStateSurvivesCacheClear(FrappeTestCase):
	"""The wipe behind test_oauth_api.TestSigninNonceSurvivesCacheClear also hit connector
	sign-ins: the in-flight state and the parked callback error are site cache keys, and
	pump.watchdog's full frappe.clear_cache() every five minutes deleted them, so a sign-in
	that spanned a tick came back to an unknown state. hooks.py lists both prefixes. Plain
	FrappeTestCase on purpose: these are cache-only and need no connector row."""

	_PROBE = "jarvis:test_non_persistent_probe"
	_STATE = "test-state-survives-clear"
	_CONNECTOR = "test-connector-survives-clear"
	_USER = "a@example.com"

	def tearDown(self):
		mcp_oauth_store.consume_state(self._STATE)
		mcp_oauth_store.take_signin_error(self._CONNECTOR, self._USER)
		frappe.cache.delete_value(self._PROBE)
		super().tearDown()

	def _clear_and_check_probe(self, clear):
		"""Run ``clear`` with an ordinary key set, and prove it really was a full clear."""
		frappe.cache.set_value(self._PROBE, "x")
		clear()
		self.assertIsNone(
			frappe.cache.get_value(self._PROBE),
			"an ordinary key must still be cleared - proves the hook, not a no-op clear",
		)

	def _ttl(self, key):
		return frappe.cache.ttl(frappe.cache.make_key(key))

	def test_hook_prefixes_cover_the_state_and_error_keys(self):
		# Read from the module: the bench may serve another checkout's hooks.
		from jarvis import hooks

		for key in (mcp_oauth_store._state_key("s"), mcp_oauth_store._signin_error_key("c", "u")):
			self.assertTrue(any(key.startswith(p) for p in hooks.persistent_cache_keys), key)

	def test_state_survives_a_clear_keeps_its_ttl_and_stays_single_use(self):
		record = {"verifier": "v", "user": self._USER}
		mcp_oauth_store.put_state(self._STATE, record)

		self._clear_and_check_probe(frappe.clear_cache)

		ttl = self._ttl(mcp_oauth_store._state_key(self._STATE))
		self.assertTrue(0 < ttl <= mcp_oauth_store.STATE_TTL_S, ttl)
		self.assertEqual(mcp_oauth_store.consume_state(self._STATE), record)
		self.assertIsNone(mcp_oauth_store.consume_state(self._STATE))

	def test_state_survives_the_watchdog_tick(self):
		from jarvis.chat.pump import WATCHDOG_LAST_COMPLETED_KEY

		mcp_oauth_store.put_state(self._STATE, {"verifier": "v"})
		self._clear_and_check_probe(
			lambda: frappe.db.set_default(WATCHDOG_LAST_COMPLETED_KEY, frappe.utils.now())
		)

		self.assertEqual(mcp_oauth_store.consume_state(self._STATE), {"verifier": "v"})

	def test_parked_signin_error_survives_a_clear_and_is_read_once(self):
		message = "We could not finish signing you in."
		mcp_oauth_store.park_signin_error(self._CONNECTOR, self._USER, message)

		self._clear_and_check_probe(frappe.clear_cache)

		ttl = self._ttl(mcp_oauth_store._signin_error_key(self._CONNECTOR, self._USER))
		self.assertTrue(0 < ttl <= mcp_oauth_store.SIGNIN_ERROR_TTL_S, ttl)
		self.assertEqual(mcp_oauth_store.take_signin_error(self._CONNECTOR, self._USER), message)
		self.assertEqual(mcp_oauth_store.take_signin_error(self._CONNECTOR, self._USER), "")
