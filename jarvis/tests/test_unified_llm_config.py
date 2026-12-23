"""Tests for Task 1: Unified LLM config — Jarvis Settings schema assertions.

Verifies:
- Jarvis Settings has models (Table), preset (Select), proxy_active (Check, read_only),
  proxy_recommended (Check, read_only) fields
- Legacy llm_model, llm_api_key, llm_provider, llm_base_url, llm_auth_mode are read_only
- Standalone Jarvis LLM Pool doctype no longer exists
- Pool Model provider + base_url fields have depends_on on credential_type=='api_key'
- Subscription Account upstream options include native-Claude 'anthropic'
"""

import json
import unittest

import frappe
from frappe.tests.utils import FrappeTestCase


def _field_map(meta):
	"""Return a dict of fieldname -> field dict from a Meta object."""
	return {f.fieldname: f for f in meta.fields}


class TestUnifiedLLMConfigSchema(FrappeTestCase):
	"""Schema-level assertions for the unified LLM config design."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.settings_meta = frappe.get_meta("Jarvis Settings")
		cls.settings_fields = _field_map(cls.settings_meta)
		cls.pool_model_meta = frappe.get_meta("Jarvis LLM Pool Model")
		cls.pool_model_fields = _field_map(cls.pool_model_meta)
		cls.sub_account_meta = frappe.get_meta("Jarvis LLM Pool Subscription Account")
		cls.sub_account_fields = _field_map(cls.sub_account_meta)

	# ------------------------------------------------------------------ #
	# Jarvis Settings — new fields
	# ------------------------------------------------------------------ #

	def test_settings_has_models_table_field(self):
		"""Jarvis Settings must have a 'models' Table field pointing to Jarvis LLM Pool Model."""
		self.assertIn("models", self.settings_fields, "Jarvis Settings must have a 'models' field")
		f = self.settings_fields["models"]
		self.assertEqual(f.fieldtype, "Table", "models field must be of type Table")
		self.assertEqual(
			f.options, "Jarvis LLM Pool Model", "models Table must link to 'Jarvis LLM Pool Model'"
		)

	def test_settings_preset_is_free_form(self):
		self.assertIn("preset", self.settings_fields)
		self.assertEqual(
			self.settings_fields["preset"].fieldtype,
			"Data",
			"preset must be Data (validated against fetched catalog keys, not a Select)",
		)

	def test_settings_has_proxy_active_check_read_only(self):
		"""Jarvis Settings must have 'proxy_active' Check field that is read_only."""
		self.assertIn(
			"proxy_active", self.settings_fields, "Jarvis Settings must have a 'proxy_active' field"
		)
		f = self.settings_fields["proxy_active"]
		self.assertEqual(f.fieldtype, "Check", "proxy_active must be of type Check")
		self.assertEqual(f.read_only, 1, "proxy_active must be read_only=1")

	def test_settings_has_proxy_recommended_check_read_only(self):
		"""Jarvis Settings must have 'proxy_recommended' Check field that is read_only."""
		self.assertIn(
			"proxy_recommended", self.settings_fields, "Jarvis Settings must have a 'proxy_recommended' field"
		)
		f = self.settings_fields["proxy_recommended"]
		self.assertEqual(f.fieldtype, "Check", "proxy_recommended must be of type Check")
		self.assertEqual(f.read_only, 1, "proxy_recommended must be read_only=1")

	# ------------------------------------------------------------------ #
	# Jarvis Settings — legacy fields become read_only
	# ------------------------------------------------------------------ #

	def test_llm_model_is_read_only(self):
		"""Legacy llm_model field must be read_only=1 (derived mirror)."""
		self.assertIn("llm_model", self.settings_fields)
		self.assertEqual(self.settings_fields["llm_model"].read_only, 1, "llm_model must be read_only=1")

	def test_llm_api_key_is_read_only(self):
		"""Legacy llm_api_key field must be read_only=1 (derived mirror)."""
		self.assertIn("llm_api_key", self.settings_fields)
		self.assertEqual(self.settings_fields["llm_api_key"].read_only, 1, "llm_api_key must be read_only=1")

	def test_llm_provider_is_read_only(self):
		"""Legacy llm_provider field must be read_only=1 (derived mirror)."""
		self.assertIn("llm_provider", self.settings_fields)
		self.assertEqual(
			self.settings_fields["llm_provider"].read_only, 1, "llm_provider must be read_only=1"
		)

	def test_llm_base_url_is_read_only(self):
		"""Legacy llm_base_url field must be read_only=1 (derived mirror)."""
		self.assertIn("llm_base_url", self.settings_fields)
		self.assertEqual(
			self.settings_fields["llm_base_url"].read_only, 1, "llm_base_url must be read_only=1"
		)

	def test_llm_auth_mode_is_read_only(self):
		"""Legacy llm_auth_mode field must be read_only=1 (derived mirror)."""
		self.assertIn("llm_auth_mode", self.settings_fields)
		self.assertEqual(
			self.settings_fields["llm_auth_mode"].read_only, 1, "llm_auth_mode must be read_only=1"
		)

	# ------------------------------------------------------------------ #
	# Standalone Jarvis LLM Pool doctype must NOT exist
	# ------------------------------------------------------------------ #

	def test_standalone_llm_pool_doctype_dropped(self):
		"""The standalone 'Jarvis LLM Pool' Single doctype must not exist."""
		exists = frappe.db.exists("DocType", "Jarvis LLM Pool")
		self.assertFalse(exists, "Jarvis LLM Pool standalone doctype must be dropped")

	# ------------------------------------------------------------------ #
	# Pool Model — provider + base_url gated on credential_type
	# ------------------------------------------------------------------ #

	def test_pool_model_provider_has_depends_on_credential_type(self):
		"""Pool Model 'provider' field must have depends_on gating on credential_type=='api_key'."""
		self.assertIn("provider", self.pool_model_fields)
		depends_on = self.pool_model_fields["provider"].depends_on or ""
		self.assertEqual(
			depends_on,
			"eval:doc.credential_type=='api_key'",
			"provider field depends_on must be exactly eval:doc.credential_type=='api_key'",
		)

	def test_pool_model_base_url_has_depends_on_credential_type(self):
		"""Pool Model 'base_url' field must have depends_on gating on credential_type=='api_key'."""
		self.assertIn("base_url", self.pool_model_fields)
		depends_on = self.pool_model_fields["base_url"].depends_on or ""
		self.assertEqual(
			depends_on,
			"eval:doc.credential_type=='api_key'",
			"base_url field depends_on must be exactly eval:doc.credential_type=='api_key'",
		)

	# ------------------------------------------------------------------ #
	# Subscription Account — Anthropic is representable for native Claude CLI
	# ------------------------------------------------------------------ #

	def test_subscription_account_upstream_includes_anthropic(self):
		"""Anthropic is stored here but never rendered into CLIProxyAPI."""
		# Read the worktree source rather than the site's last-migrated metadata;
		# isolated-worktree tests intentionally do not mutate the developer's site.
		from pathlib import Path

		doctype_path = (
			Path(__file__).parents[1]
			/ "jarvis"
			/ "doctype"
			/ "jarvis_llm_pool_subscription_account"
			/ "jarvis_llm_pool_subscription_account.json"
		)
		fields = {f["fieldname"]: f for f in json.loads(doctype_path.read_text())["fields"]}
		self.assertIn("upstream", fields)
		options = fields["upstream"].get("options") or ""
		option_list = [o.strip() for o in options.split("\n") if o.strip()]
		self.assertIn("anthropic", option_list)


# ---------------------------------------------------------------------------
# Task 2: pool_serialize re-sourced from settings.models + hygiene tests
# ---------------------------------------------------------------------------


def _make_settings_with_models(models_rows):
	"""Build a minimal in-memory settings-like object without saving to DB.

	Uses frappe._dict so that _get_password adapter works (hasattr(doc, 'get') path).
	models_rows is a list of frappe._dict; accounts inside subscription models
	are also frappe._dict objects.
	"""
	settings = frappe._dict(
		models=models_rows,
		preset=None,
		routing_mode="dynamic",
	)
	return settings


def _api_key_model(**kwargs):
	defaults = frappe._dict(
		model="gpt-4o",
		tier="strong",
		order=0,
		enabled=1,
		credential_type="api_key",
		api_key="sk-test-key",
		provider="openai_compat",
		base_url="https://api.openai.com",
		rotation=None,
		accounts=[],
	)
	defaults.update(kwargs)
	return defaults


def _subscription_model(**kwargs):
	defaults = frappe._dict(
		model="gpt-5.5",
		tier="cheap",
		order=1,
		enabled=1,
		credential_type="subscription",
		api_key=None,
		provider="",
		base_url="",
		rotation="round_robin",
		accounts=[],
	)
	defaults.update(kwargs)
	return defaults


def _account(
	upstream="openai", account_ref="ACC_001", label="test@example.com", oauth_blob='{"token":"abc"}'
):
	return frappe._dict(
		upstream=upstream,
		account_ref=account_ref,
		label=label,
		oauth_blob=oauth_blob,
	)


class TestProviderNormalization(FrappeTestCase):
	"""Phase-1 API-key expansion: normalize_provider maps new provider labels."""

	def test_xai_grok_normalizes_to_xai(self):
		from jarvis.jarvis.pool_serialize import normalize_provider

		# xAI Grok is a native Bifrost provider; its label normalizes to "xai".
		self.assertEqual(normalize_provider("xAI Grok"), "xai")

	def test_glm_zai_normalizes_to_zai(self):
		from jarvis.jarvis.pool_serialize import normalize_provider

		# GLM / Z.ai is a first-class STORED provider id, same as every other
		# alias: a dropdown label round-trips to its OWN canonical id, not a
		# different provider's. (It has no native Bifrost provider, so it
		# rides the openai-compatible custom-endpoint transport - but that
		# collapse happens only at wire-serialization time, in
		# build_pool_payload; see test_xai_and_glm_serialize_into_pool_payload
		# below.) Regression test for the bug where storage-time collapsing
		# onto "openai_compat" made a saved GLM row permanently render as
		# "OpenAI-Compatible" everywhere the pool was displayed.
		self.assertEqual(normalize_provider("GLM / Z.ai"), "zai")
		# Passthrough: a row already stored as "zai" re-normalizes to itself.
		self.assertEqual(normalize_provider("zai"), "zai")

	def test_existing_labels_unchanged(self):
		from jarvis.jarvis.pool_serialize import normalize_provider

		self.assertEqual(normalize_provider("Groq"), "groq")
		self.assertEqual(normalize_provider("Moonshot (Kimi)"), "moonshot")
		self.assertEqual(normalize_provider("OpenAI-Compatible"), "openai_compat")

	def test_xai_and_glm_serialize_into_pool_payload(self):
		# The actual feature: build_pool_payload emits xAI as the native "xai"
		# provider and GLM/Z.ai as an openai_compat custom provider (base_url
		# kept). This is the wire-payload guarantee: it must stay exactly
		# "openai_compat" even though normalize_provider now returns "zai" for
		# GLM/Z.ai - the collapse moved into build_pool_payload's
		# _wire_provider(), not away entirely. A GLM row's stored provider
		# ("GLM / Z.ai" label, or the persisted "zai" id) must both serialize
		# identically here so the Bifrost payload never changes shape.
		from jarvis.jarvis.pool_serialize import build_pool_payload

		xai = _api_key_model(
			provider="xAI Grok", model="grok-4.5", base_url="https://api.x.ai/v1", api_key="xk", order=0
		)
		glm = _api_key_model(
			provider="GLM / Z.ai",
			model="glm-4.6",
			base_url="https://api.z.ai/api/paas/v4",
			api_key="zk",
			order=1,
		)
		settings = _make_settings_with_models([xai, glm])
		spec, _api_keys, _ = build_pool_payload(settings)
		prov = {m["model"]: m.get("provider") for m in spec["models"]}
		base = {m["model"]: m.get("base_url") for m in spec["models"]}
		self.assertEqual(prov["grok-4.5"], "xai")  # native passthrough
		self.assertEqual(prov["glm-4.6"], "openai_compat")  # GLM rides openai_compat
		self.assertEqual(base["glm-4.6"], "https://api.z.ai/api/paas/v4")

	def test_glm_zai_already_stored_as_id_serializes_same_as_label(self):
		# A row already persisted with the new first-class "zai" id (the
		# normal post-fix state) must serialize onto the wire IDENTICALLY to
		# one that still carries the raw "GLM / Z.ai" label - build_pool_payload
		# re-normalizes before collapsing, so storage shape never leaks into
		# the Bifrost payload.
		from jarvis.jarvis.pool_serialize import build_pool_payload

		glm = _api_key_model(
			provider="zai", model="glm-4.6", base_url="https://api.z.ai/api/paas/v4", api_key="zk", order=0
		)
		settings = _make_settings_with_models([glm])
		spec, _api_keys, _ = build_pool_payload(settings)
		self.assertEqual(spec["models"][0]["provider"], "openai_compat")
		self.assertEqual(spec["models"][0]["base_url"], "https://api.z.ai/api/paas/v4")

	def test_validate_models_requires_base_url_for_zai(self):
		# Defense in depth: the same base_url requirement that already gated
		# openai_compat/vllm must cover zai now that it is a distinct stored
		# id, or a GLM row could be saved with no endpoint and every turn on
		# it would fail. (The frontend already blocks this client-side; this
		# is the server-side backstop the frontend validator mirrors.)
		from jarvis.jarvis.pool_serialize import validate_models

		glm_no_url = _api_key_model(provider="zai", model="glm-4.6", base_url="", api_key="zk", order=0)
		settings = _make_settings_with_models([glm_no_url])
		errors = validate_models(settings)
		self.assertTrue(
			any("requires a base_url" in e for e in errors),
			f"expected a base_url error for a zai row with no base_url, got: {errors}",
		)

	# ------------------------------------------------------------------ #
	# GLM Coding Plan ("zai_coding"): a SEPARATE z.ai product from
	# pay-as-you-go "zai" above, added after live discovery that a Coding
	# Plan key authenticates fine but reports "insufficient balance" (z.ai
	# error 1113) on the pay-as-you-go endpoint - a different balance, a
	# different endpoint, so a distinct stored id (never collapsed onto
	# "zai"). Both ride the same openai-compatible wire transport.
	# ------------------------------------------------------------------ #

	def test_glm_coding_plan_normalizes_to_zai_coding(self):
		from jarvis.jarvis.pool_serialize import normalize_provider

		self.assertEqual(normalize_provider("GLM / Z.ai (Coding Plan)"), "zai_coding")
		# Passthrough, same as every other canonical id.
		self.assertEqual(normalize_provider("zai_coding"), "zai_coding")
		# The two GLM ids are DISTINCT - never collapse into each other at
		# the storage layer (only their wire transport happens to coincide).
		self.assertNotEqual(
			normalize_provider("GLM / Z.ai (Coding Plan)"),
			normalize_provider("GLM / Z.ai"),
		)

	def test_glm_coding_plan_serializes_to_openai_compat_with_its_own_base_url(self):
		# Same wire-collapse guarantee as the standard GLM row, but the
		# coding-plan row must keep ITS OWN base_url (the coding endpoint),
		# not the pay-as-you-go one - the whole point of the two ids existing
		# separately is that they point at different URLs.
		from jarvis.jarvis.pool_serialize import build_pool_payload

		glm_coding = _api_key_model(
			provider="GLM / Z.ai (Coding Plan)",
			model="glm-4.6",
			base_url="https://api.z.ai/api/coding/paas/v4",
			api_key="zk",
			order=0,
		)
		settings = _make_settings_with_models([glm_coding])
		spec, _api_keys, _ = build_pool_payload(settings)
		self.assertEqual(spec["models"][0]["provider"], "openai_compat")
		self.assertEqual(spec["models"][0]["base_url"], "https://api.z.ai/api/coding/paas/v4")

	def test_standard_zai_wire_payload_unaffected_by_the_coding_plan_sibling(self):
		# Regression lock: adding "zai_coding" must NOT change one byte of the
		# standard "zai" row's wire output. Same assertions as
		# test_xai_and_glm_serialize_into_pool_payload, re-run in a pool that
		# ALSO contains a coding-plan row, to catch any cross-talk between the
		# two _WIRE_PROVIDER_OVERRIDES entries.
		from jarvis.jarvis.pool_serialize import build_pool_payload

		glm = _api_key_model(
			provider="GLM / Z.ai",
			model="glm-4.6",
			base_url="https://api.z.ai/api/paas/v4",
			api_key="zk",
			order=0,
		)
		glm_coding = _api_key_model(
			provider="GLM / Z.ai (Coding Plan)",
			model="glm-4.6-coding",
			base_url="https://api.z.ai/api/coding/paas/v4",
			api_key="zck",
			order=1,
		)
		settings = _make_settings_with_models([glm, glm_coding])
		spec, api_keys, _ = build_pool_payload(settings)
		prov = {m["model"]: m.get("provider") for m in spec["models"]}
		base = {m["model"]: m.get("base_url") for m in spec["models"]}
		self.assertEqual(prov["glm-4.6"], "openai_compat")
		self.assertEqual(base["glm-4.6"], "https://api.z.ai/api/paas/v4")
		self.assertEqual(prov["glm-4.6-coding"], "openai_compat")
		self.assertEqual(base["glm-4.6-coding"], "https://api.z.ai/api/coding/paas/v4")
		# Each row keeps its own api_key under its own key_ref - no collision.
		self.assertEqual(len(api_keys), 2)

	def test_validate_models_requires_base_url_for_zai_coding(self):
		from jarvis.jarvis.pool_serialize import validate_models

		glm_coding_no_url = _api_key_model(
			provider="zai_coding", model="glm-4.6", base_url="", api_key="zk", order=0
		)
		settings = _make_settings_with_models([glm_coding_no_url])
		errors = validate_models(settings)
		self.assertTrue(
			any("requires a base_url" in e for e in errors),
			f"expected a base_url error for a zai_coding row with no base_url, got: {errors}",
		)

	# ------------------------------------------------------------------ #
	# jarvis#767: blank base_url on groq/deepseek is backfilled from the
	# bundled catalog's default_base_url, so the emitted pool spec never
	# asks cliproxy to guess an endpoint. Deliberately narrowed to just
	# these two providers (the issue's exact scope) - every other catalog
	# provider with a default_base_url (openai, mistral, xai, zai, ...)
	# keeps today's behavior: a blank base_url stays blank in the spec.
	# ------------------------------------------------------------------ #

	def test_groq_blank_base_url_is_backfilled_from_catalog(self):
		from jarvis.jarvis.pool_serialize import build_pool_payload

		groq = _api_key_model(
			provider="groq", model="llama-3.3-70b-versatile", base_url="", api_key="gk", order=0
		)
		settings = _make_settings_with_models([groq])
		spec, _api_keys, _ = build_pool_payload(settings)
		self.assertEqual(spec["models"][0]["base_url"], "https://api.groq.com/openai/v1")

	def test_deepseek_blank_base_url_is_backfilled_from_catalog(self):
		from jarvis.jarvis.pool_serialize import build_pool_payload

		deepseek = _api_key_model(
			provider="deepseek", model="deepseek-v4-flash", base_url="", api_key="dk", order=0
		)
		settings = _make_settings_with_models([deepseek])
		spec, _api_keys, _ = build_pool_payload(settings)
		self.assertEqual(spec["models"][0]["base_url"], "https://api.deepseek.com")

	def test_explicit_base_url_is_never_overridden_by_the_catalog_default(self):
		# An operator-supplied base_url (even one pointed at a proxy/mirror
		# that differs from the catalog default) must pass through unchanged
		# - the backfill only ever fills a BLANK value, never second-guesses one.
		from jarvis.jarvis.pool_serialize import build_pool_payload

		groq = _api_key_model(
			provider="groq",
			model="llama-3.3-70b-versatile",
			base_url="https://groq.my-mirror.example.com/v1",
			api_key="gk",
			order=0,
		)
		settings = _make_settings_with_models([groq])
		spec, _api_keys, _ = build_pool_payload(settings)
		self.assertEqual(spec["models"][0]["base_url"], "https://groq.my-mirror.example.com/v1")

	def test_validate_models_passes_for_groq_and_deepseek_with_blank_base_url(self):
		# The backfill happens in build_pool_payload only; validate_models
		# must already treat groq/deepseek as not requiring an operator-typed
		# base_url (they were never in the openai_compat/vllm/zai/zai_coding
		# gate at pool_serialize.py:592), and this fix must not change that.
		from jarvis.jarvis.pool_serialize import validate_models

		groq = _api_key_model(
			provider="groq", model="llama-3.3-70b-versatile", base_url="", api_key="gk", order=0
		)
		deepseek = _api_key_model(
			provider="deepseek", model="deepseek-v4-flash", base_url="", api_key="dk", order=1
		)
		settings = _make_settings_with_models([groq, deepseek])
		self.assertEqual(validate_models(settings), [])

	def test_backfill_is_scoped_to_groq_and_deepseek_only(self):
		# Regression lock for the narrowing: openai has a non-empty
		# default_base_url in the bundled catalog too, but jarvis#767's
		# backfill must NOT extend to it (or to any provider besides groq
		# and deepseek) - a blank base_url on any other provider stays
		# blank in the emitted spec, exactly like before this fix.
		from jarvis.jarvis.pool_serialize import build_pool_payload

		openai = _api_key_model(provider="openai", model="gpt-4o", base_url="", api_key="ok", order=0)
		settings = _make_settings_with_models([openai])
		spec, _api_keys, _ = build_pool_payload(settings)
		self.assertNotIn("base_url", spec["models"][0])


class TestPoolSerializeFromSettings(FrappeTestCase):
	"""Task 2: Direct-call tests for build_pool_payload / validate_models / compute_proxy_active."""

	# ------------------------------------------------------------------ #
	# Imports
	# ------------------------------------------------------------------ #

	def _imports(self):
		from jarvis.jarvis.pool_serialize import (
			build_pool_payload,
			compute_proxy_active,
			validate_models,
		)

		return build_pool_payload, validate_models, compute_proxy_active

	# ------------------------------------------------------------------ #
	# (a) Secrets out of spec
	# ------------------------------------------------------------------ #

	def test_secrets_not_in_spec(self):
		"""API key values must NOT appear in the serialized spec dict."""
		build_pool_payload, _, _ = self._imports()
		m = _api_key_model(api_key="super-secret-key-xyz")
		settings = _make_settings_with_models([m])
		spec, api_keys, _ = build_pool_payload(settings)
		# secret must not appear anywhere in spec
		self.assertNotIn("super-secret-key-xyz", str(spec))
		# secret must be in api_keys under the key_ref
		self.assertTrue(any(v == "super-secret-key-xyz" for v in api_keys.values()))

	# ------------------------------------------------------------------ #
	# (b) Subscription entry omits provider/base_url
	# ------------------------------------------------------------------ #

	def test_subscription_model_omits_provider_and_base_url(self):
		"""Subscription models must NOT emit provider or base_url in the spec."""
		build_pool_payload, _, _ = self._imports()
		acc = _account()
		m = _subscription_model(accounts=[acc], provider="openai_compat", base_url="https://api.openai.com")
		settings = _make_settings_with_models([m])
		spec, _, _ = build_pool_payload(settings)
		entry = spec["models"][0]
		self.assertNotIn("provider", entry, "subscription entry must not emit provider")
		self.assertNotIn("base_url", entry, "subscription entry must not emit base_url")

	def test_claude_subscription_serializes_as_native_cli_not_proxy_subscription(self):
		# CLAUDE-LOGIN-CONTRACT.md: the browser sign-in flow captures no secret at
		# all - the login-kind blob carries only a (possibly blank) account_email.
		build_pool_payload, validate_models, _ = self._imports()
		acc = _account(
			upstream="anthropic",
			account_ref="CLAUDE_001",
			oauth_blob=json.dumps(
				{
					"type": "oauth",
					"provider": "anthropic",
					"credential_kind": "claude_cli_login",
					"account_email": "me@example.com",
				}
			),
		)
		m = _subscription_model(provider="anthropic", model="claude-opus-4-8", order=0, accounts=[acc])
		settings = _make_settings_with_models([m])
		self.assertEqual(validate_models(settings), [])
		spec, api_keys, oauth_blobs = build_pool_payload(settings)
		entry = spec["models"][0]
		self.assertEqual(entry["provider"], "anthropic_cli")
		self.assertEqual(entry["key_ref"], "CLAUDE_001")
		self.assertNotIn("subscription", entry)
		self.assertEqual(api_keys, {})
		self.assertEqual(oauth_blobs["CLAUDE_001"]["account_email"], "me@example.com")
		self.assertNotIn("access", oauth_blobs["CLAUDE_001"])

	def test_claude_subscription_with_the_old_setup_token_blob_is_rejected(self):
		# The portable `claude setup-token` blob kind is REMOVED: a row still
		# holding it (e.g. from before this migration) must fail validation and
		# force a reconnect through the browser sign-in relay, never be silently
		# accepted.
		_, validate_models, _ = self._imports()
		acc = _account(
			upstream="anthropic",
			account_ref="CLAUDE_001",
			oauth_blob=json.dumps(
				{
					"type": "oauth",
					"provider": "anthropic",
					"credential_kind": "claude_setup_token",
					"access": "sk-ant-oat" + ("x" * 48),
				}
			),
		)
		m = _subscription_model(provider="anthropic", model="claude-opus-4-8", order=0, accounts=[acc])
		settings = _make_settings_with_models([m])
		errors = validate_models(settings)
		self.assertTrue(any("malformed" in e for e in errors), errors)

	def test_codex_and_claude_supports_claude_primary_or_last(self):
		_, validate_models, _ = self._imports()
		claude_blob = json.dumps(
			{
				"type": "oauth",
				"provider": "anthropic",
				"credential_kind": "claude_cli_login",
				"account_email": "me@example.com",
			}
		)
		claude = _subscription_model(
			provider="anthropic",
			model="claude-opus-4-8",
			order=0,
			accounts=[_account(upstream="anthropic", account_ref="C", oauth_blob=claude_blob)],
		)
		codex = _subscription_model(order=1, accounts=[_account(upstream="openai", account_ref="O")])
		self.assertEqual(validate_models(_make_settings_with_models([claude, codex])), [])
		claude.order = 1
		codex.order = 0
		self.assertEqual(validate_models(_make_settings_with_models([codex, claude])), [])
		api_fallback = _api_key_model(order=2)
		errors = validate_models(_make_settings_with_models([codex, claude, api_fallback]))
		self.assertTrue(any("first or last" in e for e in errors), errors)

	# ------------------------------------------------------------------ #
	# (c) Mixed upstream across accounts → validate_models error
	# ------------------------------------------------------------------ #

	def test_mixed_upstream_across_accounts_is_a_validate_error(self):
		"""Accounts with different upstreams in one subscription model → validate_models error."""
		_, validate_models, _ = self._imports()
		acc1 = _account(upstream="openai", account_ref="ACC_001")
		acc2 = _account(upstream="google", account_ref="ACC_002")
		m = _subscription_model(accounts=[acc1, acc2])
		settings = _make_settings_with_models([m])
		errors = validate_models(settings)
		self.assertTrue(
			any("upstream" in e.lower() or "mixed" in e.lower() or "consistent" in e.lower() for e in errors),
			f"Expected upstream consistency error, got: {errors}",
		)

	def test_unsupported_upstream_is_a_validate_error(self):
		"""A typo'd/unsupported subscription upstream is rejected (enum guard lost
		in the JSON migration, re-enforced). #200 review #6."""
		_, validate_models, _ = self._imports()
		m = _subscription_model(accounts=[_account(upstream="gogle", account_ref="ACC_001")])
		settings = _make_settings_with_models([m])
		errors = validate_models(settings)
		self.assertTrue(
			any("unsupported upstream" in e.lower() for e in errors),
			f"Expected an unsupported-upstream error, got: {errors}",
		)

	def test_supported_upstreams_pass_validation(self):
		"""openai + google are still accepted (no false positive from the guard)."""
		_, validate_models, _ = self._imports()
		for up in ("openai", "google"):
			m = _subscription_model(accounts=[_account(upstream=up, account_ref=f"ACC_{up}")])
			settings = _make_settings_with_models([m])
			errors = validate_models(settings)
			self.assertFalse(
				any("unsupported upstream" in e.lower() for e in errors),
				f"upstream={up!r} must be accepted, got: {errors}",
			)

	# ------------------------------------------------------------------ #
	# (d) Duplicate account_ref → validate_models error
	# ------------------------------------------------------------------ #

	def test_duplicate_account_ref_is_a_validate_error(self):
		"""Same account_ref used in two different models → validate_models error."""
		_, validate_models, _ = self._imports()
		acc1 = _account(upstream="openai", account_ref="DUPE_REF")
		acc2 = _account(upstream="openai", account_ref="DUPE_REF")
		m1 = _subscription_model(accounts=[acc1], model="gpt-5.5", order=0)
		m2 = _subscription_model(accounts=[acc2], model="gpt-4o-mini", tier="strong", order=1)
		settings = _make_settings_with_models([m1, m2])
		errors = validate_models(settings)
		self.assertTrue(
			any("duplicate" in e.lower() or "account_ref" in e.lower() for e in errors),
			f"Expected duplicate account_ref error, got: {errors}",
		)

	# ------------------------------------------------------------------ #
	# (e) Blank api_key on enabled api_key model → validate_models error
	# ------------------------------------------------------------------ #

	def test_blank_api_key_on_enabled_model_is_a_validate_error(self):
		"""Enabled api_key model with empty key → validate_models error (no dangling key_ref)."""
		_, validate_models, _ = self._imports()
		m = _api_key_model(api_key="", enabled=1)
		settings = _make_settings_with_models([m])
		errors = validate_models(settings)
		self.assertTrue(
			any("api_key" in e.lower() or "key" in e.lower() or "blank" in e.lower() for e in errors),
			f"Expected blank api_key error, got: {errors}",
		)

	# ------------------------------------------------------------------ #
	# (f) Empty subscription accounts → validate_models error
	# ------------------------------------------------------------------ #

	def test_empty_accounts_on_enabled_subscription_model_is_a_validate_error(self):
		"""Enabled subscription model with no accounts → validate_models error."""
		_, validate_models, _ = self._imports()
		m = _subscription_model(accounts=[], enabled=1)
		settings = _make_settings_with_models([m])
		errors = validate_models(settings)
		self.assertTrue(
			any("account" in e.lower() or "empty" in e.lower() for e in errors),
			f"Expected empty accounts error, got: {errors}",
		)

	# ------------------------------------------------------------------ #
	# (g) Malformed oauth_blob → validate_models error STRING (no raise)
	# ------------------------------------------------------------------ #

	def test_malformed_oauth_blob_returns_error_string_not_raise(self):
		"""Malformed JSON in oauth_blob must produce a validate_models error string — NOT raise."""
		build_pool_payload, validate_models, _ = self._imports()
		acc = _account(oauth_blob="{not valid json!!!")
		m = _subscription_model(accounts=[acc])
		settings = _make_settings_with_models([m])

		# validate_models must NOT raise — must return list with an error
		try:
			errors = validate_models(settings)
		except Exception as exc:
			self.fail(f"validate_models raised an exception on malformed oauth_blob: {exc}")
		self.assertTrue(
			any(
				"oauth" in e.lower() or "json" in e.lower() or "blob" in e.lower() or "malformed" in e.lower()
				for e in errors
			),
			f"Expected malformed oauth_blob error string, got: {errors}",
		)

		# build_pool_payload must also NOT raise
		try:
			build_pool_payload(settings)
		except Exception as exc:
			self.fail(f"build_pool_payload raised on malformed oauth_blob: {exc}")

	# ------------------------------------------------------------------ #
	# (h) compute_pool_mode — "is this config a POOL" (picks the sync leg)
	# ------------------------------------------------------------------ #

	def test_compute_pool_mode_true_when_two_enabled_models(self):
		"""compute_pool_mode is True when ≥2 models are enabled."""
		from jarvis.jarvis.pool_serialize import compute_pool_mode

		m1 = _api_key_model(enabled=1)
		m2 = _api_key_model(model="gpt-4-turbo", enabled=1, order=1)
		settings = _make_settings_with_models([m1, m2])
		self.assertTrue(compute_pool_mode(settings))

	def test_compute_pool_mode_true_when_preset_set(self):
		"""compute_pool_mode is True when preset is set (even with only 1 model)."""
		from jarvis.jarvis.pool_serialize import compute_pool_mode

		m = _api_key_model(enabled=1)
		settings = _make_settings_with_models([m])
		settings.preset = "Cost-saver"
		self.assertTrue(compute_pool_mode(settings))

	def test_compute_pool_mode_false_when_one_model_no_preset(self):
		"""compute_pool_mode is False for exactly 1 enabled model and no preset."""
		from jarvis.jarvis.pool_serialize import compute_pool_mode

		m = _api_key_model(enabled=1)
		settings = _make_settings_with_models([m])
		settings.preset = None
		self.assertFalse(compute_pool_mode(settings))

	def test_compute_pool_mode_false_for_a_fresh_lone_renderable_subscription(self):
		"""jarvis#715: a lone subscription on a provider agent can serve
		NATIVELY (openai, per the bundled catalog's renderer_id), with no prior
		pool history, needs no sidecar at all - the direct leg serves it.
		"""
		from jarvis.jarvis.pool_serialize import compute_pool_mode

		settings = _make_settings_with_models([_subscription_model(accounts=[_account(upstream="openai")])])
		settings.preset = None
		self.assertFalse(compute_pool_mode(settings))

	def test_compute_pool_mode_true_for_a_lone_claude_subscription(self):
		"""Claude is agent-direct but must use the pool sync leg, which owns
		the native ``anthropic_cli`` wire marker and encrypted setup-token blob."""
		from jarvis.jarvis.pool_serialize import compute_pool_mode, compute_proxy_active

		settings = _make_settings_with_models(
			[
				_subscription_model(
					provider="anthropic",
					model="claude-opus-4-8",
					accounts=[_account(upstream="anthropic")],
				)
			]
		)
		settings.preset = None
		self.assertTrue(compute_pool_mode(settings))
		self.assertFalse(compute_proxy_active(settings))

	def test_compute_pool_mode_true_for_a_fresh_lone_google_subscription(self):
		"""Google's chat subscription was removed 2026-08-19 (Google discontinued
		login-with-Google for Gemini); the bundled catalog's google row now
		carries an empty renderer_id (and supports_subscription=False), so
		google is no longer a direct-renderable upstream. A lone google
		subscription row (e.g. stale pre-removal tenant data) now takes the
		pool leg like Kimi/xAI, not the jarvis#715 direct-leg exception."""
		from jarvis.jarvis.pool_serialize import compute_pool_mode

		settings = _make_settings_with_models([_subscription_model(accounts=[_account(upstream="google")])])
		settings.preset = None
		self.assertTrue(compute_pool_mode(settings))

	def test_compute_pool_mode_true_for_a_lone_subscription_already_pool_synced(self):
		"""THE RETROACTIVITY PIN (jarvis#715): an already-provisioned tenant - its
		OAuth blob sits in cliproxy's auth dir and llm_pool_synced_at is stamped -
		must NOT be flipped onto a leg it has no evidence of ever having applied,
		even though its upstream is otherwise renderable. This is the exact
		scenario the issue's own "Existing" verification run protects.
		"""
		from jarvis.jarvis.pool_serialize import compute_pool_mode

		settings = _make_settings_with_models([_subscription_model(accounts=[_account(upstream="openai")])])
		settings.preset = None
		settings.llm_pool_synced_at = "2026-08-01 00:00:00"
		self.assertTrue(compute_pool_mode(settings))

	def test_compute_pool_mode_true_for_a_lone_kimi_subscription(self):
		"""Kimi has NO agent-native auth flow at all (bundled catalog:
		renderer_id ""), so it stays on the pool leg regardless of history."""
		from jarvis.jarvis.pool_serialize import compute_pool_mode

		settings = _make_settings_with_models([_subscription_model(accounts=[_account(upstream="kimi")])])
		settings.preset = None
		self.assertTrue(compute_pool_mode(settings))

	def test_compute_pool_mode_true_for_a_lone_xai_subscription(self):
		"""xAI has no fleet-template arm yet (renderer_id ""), even though
		agent's own bundle can authenticate it natively - see the jarvis#715
		thread. Stays on the pool leg until a template arm + catalog id ship."""
		from jarvis.jarvis.pool_serialize import compute_pool_mode

		settings = _make_settings_with_models([_subscription_model(accounts=[_account(upstream="xai")])])
		settings.preset = None
		self.assertTrue(compute_pool_mode(settings))

	def test_compute_pool_mode_true_for_a_subscription_with_two_accounts(self):
		"""Two accounts on one subscription model means rotation, which only
		cliproxy implements - the direct leg has no rotation concept."""
		from jarvis.jarvis.pool_serialize import compute_pool_mode

		settings = _make_settings_with_models(
			[
				_subscription_model(
					accounts=[
						_account(upstream="openai", account_ref="ACC_1"),
						_account(upstream="openai", account_ref="ACC_2"),
					]
				)
			]
		)
		settings.preset = None
		self.assertTrue(compute_pool_mode(settings))

	def test_compute_pool_mode_true_for_a_lone_subscription_with_a_preset(self):
		"""A preset always routes through the pool leg, even for a single
		otherwise-renderable subscription."""
		from jarvis.jarvis.pool_serialize import compute_pool_mode

		settings = _make_settings_with_models([_subscription_model(accounts=[_account(upstream="openai")])])
		settings.preset = "Cost-saver"
		self.assertTrue(compute_pool_mode(settings))

	# ------------------------------------------------------------------ #
	# (h2) compute_proxy_active — "is a Bifrost/cliproxy sidecar DEPLOYED"
	# ------------------------------------------------------------------ #

	def test_compute_proxy_active_false_for_a_pure_api_key_pool(self):
		"""A pool whose every enabled model is a BYO api key gets NO sidecar.

		jarvis-fleet-agent renders it agent-direct (``pool_render.is_byo_direct``):
		each credential becomes its own provider INSIDE agent and agent drives
		failover natively. Reporting proxy_active here is what made every unpinned
		"Auto" turn patch its session to the Bifrost-only "jarvis-pool" placeholder,
		which the container rejected with model_not_found.
		"""
		_, _, compute_proxy_active = self._imports()
		m1 = _api_key_model(enabled=1)
		m2 = _api_key_model(model="gpt-4-turbo", enabled=1, order=1)
		settings = _make_settings_with_models([m1, m2])
		self.assertFalse(compute_proxy_active(settings))

	def test_compute_proxy_active_false_for_an_api_key_pool_with_a_preset(self):
		"""A preset does not conjure a sidecar — only a subscription does."""
		_, _, compute_proxy_active = self._imports()
		settings = _make_settings_with_models([_api_key_model(enabled=1)])
		settings.preset = "Cost-saver"
		self.assertFalse(compute_proxy_active(settings))

	def test_compute_proxy_active_false_for_claude_cli_plus_api_key(self):
		_, _, compute_proxy_active = self._imports()
		settings = _make_settings_with_models(
			[
				_subscription_model(
					provider="anthropic",
					model="claude-opus-4-8",
					order=0,
					accounts=[_account(upstream="anthropic")],
				),
				_api_key_model(order=1),
			]
		)
		self.assertFalse(compute_proxy_active(settings))

	def test_compute_proxy_active_true_when_the_pool_holds_a_subscription(self):
		"""Any enabled subscription keeps the pool on the Bifrost+cliproxy path."""
		_, _, compute_proxy_active = self._imports()
		settings = _make_settings_with_models(
			[_api_key_model(enabled=1), _subscription_model(accounts=[_account()])]
		)
		self.assertTrue(compute_proxy_active(settings))

	def test_compute_proxy_active_ignores_a_disabled_subscription(self):
		"""A DISABLED subscription row deploys nothing — the pool is still BYO-direct."""
		_, _, compute_proxy_active = self._imports()
		settings = _make_settings_with_models(
			[
				_api_key_model(enabled=1),
				_api_key_model(model="gpt-4-turbo", enabled=1, order=1),
				_subscription_model(enabled=0, accounts=[_account()]),
			]
		)
		self.assertFalse(compute_proxy_active(settings))

	def test_compute_proxy_active_false_when_one_model_no_preset(self):
		"""compute_proxy_active is False for exactly 1 enabled api-key model."""
		_, _, compute_proxy_active = self._imports()
		m = _api_key_model(enabled=1)
		settings = _make_settings_with_models([m])
		settings.preset = None
		self.assertFalse(compute_proxy_active(settings))

	# ------------------------------------------------------------------ #
	# (h4) compute_proxy_active mirrors compute_pool_mode's jarvis#715 exception
	# ------------------------------------------------------------------ #

	def test_compute_proxy_active_false_for_a_fresh_lone_renderable_subscription(self):
		"""jarvis#715: no sidecar is deployed for the exact config compute_pool_mode
		now also routes direct - the #498 invariant (proxy_active implies
		pool_mode) requires both predicates agree."""
		_, _, compute_proxy_active = self._imports()
		settings = _make_settings_with_models([_subscription_model(accounts=[_account(upstream="openai")])])
		settings.preset = None
		self.assertFalse(compute_proxy_active(settings))

	def test_compute_proxy_active_true_for_a_lone_subscription_already_pool_synced(self):
		"""Mirrors the retroactivity pin: an already-provisioned tenant keeps its
		sidecar reported until it demonstrably has none (a fresh reconnect)."""
		_, _, compute_proxy_active = self._imports()
		settings = _make_settings_with_models([_subscription_model(accounts=[_account(upstream="openai")])])
		settings.preset = None
		settings.llm_pool_synced_at = "2026-08-01 00:00:00"
		self.assertTrue(compute_proxy_active(settings))

	def test_compute_proxy_active_true_for_a_lone_kimi_subscription(self):
		"""Kimi has no agent-native auth flow - cliproxy is doing genuine work."""
		_, _, compute_proxy_active = self._imports()
		settings = _make_settings_with_models([_subscription_model(accounts=[_account(upstream="kimi")])])
		settings.preset = None
		self.assertTrue(compute_proxy_active(settings))

	# ------------------------------------------------------------------ #
	# (h5) The #498 invariant, pinned permanently: proxy_active implies
	# pool_mode over every settings shape this module can build. jarvis#715's
	# own postmortem asked for this: "an invariant test... over every settings
	# shape... assert compute_proxy_active(settings) implies compute_pool_mode
	# (settings). That pins the #498 class rather than one case of it."
	# ------------------------------------------------------------------ #

	def test_proxy_active_implies_pool_mode_over_every_shape(self):
		from jarvis.jarvis.pool_serialize import compute_pool_mode, compute_proxy_active

		def settings_for(models, preset=None, pool_synced=None):
			s = _make_settings_with_models(models)
			s.preset = preset
			if pool_synced is not None:
				s.llm_pool_synced_at = pool_synced
			return s

		shapes = [
			("lone api key", settings_for([_api_key_model(enabled=1)])),
			(
				"lone subscription, fresh, openai",
				settings_for([_subscription_model(accounts=[_account(upstream="openai")])]),
			),
			(
				"lone subscription, fresh, google",
				settings_for([_subscription_model(accounts=[_account(upstream="google")])]),
			),
			(
				"lone subscription, already pool-synced",
				settings_for(
					[_subscription_model(accounts=[_account(upstream="openai")])],
					pool_synced="2026-08-01 00:00:00",
				),
			),
			(
				"lone subscription, kimi (no renderer)",
				settings_for([_subscription_model(accounts=[_account(upstream="kimi")])]),
			),
			(
				"lone subscription, xai (no renderer)",
				settings_for([_subscription_model(accounts=[_account(upstream="xai")])]),
			),
			(
				"lone subscription, two accounts",
				settings_for(
					[
						_subscription_model(
							accounts=[
								_account(upstream="openai", account_ref="A1"),
								_account(upstream="openai", account_ref="A2"),
							]
						)
					]
				),
			),
			(
				"lone subscription with a preset",
				settings_for(
					[_subscription_model(accounts=[_account(upstream="openai")])], preset="Cost-saver"
				),
			),
			(
				"two-model api-key pool",
				settings_for(
					[_api_key_model(enabled=1), _api_key_model(model="gpt-4-turbo", enabled=1, order=1)]
				),
			),
			(
				"mixed api-key + subscription pool",
				settings_for([_api_key_model(enabled=1), _subscription_model(accounts=[_account()])]),
			),
			("empty config", settings_for([])),
		]
		for label, settings in shapes:
			with self.subTest(shape=label):
				if compute_proxy_active(settings):
					self.assertTrue(
						compute_pool_mode(settings),
						f"{label}: proxy_active=True but pool_mode=False (#498 shape)",
					)

	# ------------------------------------------------------------------ #
	# (h3) pool_primary_model — what the container runs by DEFAULT
	# ------------------------------------------------------------------ #

	def test_pool_primary_model_is_the_lowest_order_row(self):
		"""Mirrors the fleet's ``ordered()``: order first, then provider, then model."""
		from jarvis.jarvis.pool_serialize import pool_primary_model

		settings = _make_settings_with_models(
			[
				_api_key_model(model="qwen2.5:3b", provider="ollama", order=5),
				_api_key_model(model="glm-4.6", provider="zai_coding", order=1),
			]
		)
		self.assertEqual(pool_primary_model(settings), "glm-4.6")

	def test_pool_primary_model_breaks_an_order_tie_on_provider_then_model(self):
		from jarvis.jarvis.pool_serialize import pool_primary_model

		settings = _make_settings_with_models(
			[
				_api_key_model(model="qwen2.5:3b", provider="ollama", order=0),
				_api_key_model(model="grok-4", provider="anthropic", order=0),
			]
		)
		self.assertEqual(pool_primary_model(settings), "grok-4")

	def test_pool_primary_model_skips_disabled_rows(self):
		from jarvis.jarvis.pool_serialize import pool_primary_model

		settings = _make_settings_with_models(
			[
				_api_key_model(model="disabled-first", provider="openai", order=0, enabled=0),
				_api_key_model(model="gpt-4o", provider="openai", order=1),
				_api_key_model(model="gpt-4-turbo", provider="openai", order=2),
			]
		)
		self.assertEqual(pool_primary_model(settings), "gpt-4o")

	def test_pool_primary_model_is_blank_when_not_a_pool(self):
		"""A single-model direct tenant has no pool primary — the flat llm_model owns it."""
		from jarvis.jarvis.pool_serialize import pool_primary_model

		settings = _make_settings_with_models([_api_key_model(enabled=1)])
		settings.preset = None
		self.assertEqual(pool_primary_model(settings), "")

	def test_pool_primary_model_survives_a_junk_order(self):
		"""pool_serialize's contract: no function raises on bad input."""
		from jarvis.jarvis.pool_serialize import pool_primary_model

		settings = _make_settings_with_models(
			[
				_api_key_model(model="gpt-4o", provider="openai", order="not-a-number"),
				_api_key_model(model="gpt-4-turbo", provider="openai", order=3),
			]
		)
		self.assertEqual(pool_primary_model(settings), "gpt-4o")

	# ------------------------------------------------------------------ #
	# No dangling key_ref: build_pool_payload only emits key_ref+api_keys together
	# ------------------------------------------------------------------ #

	def test_no_dangling_key_ref_when_api_key_is_blank(self):
		"""A model with blank api_key must not emit a key_ref pointing to nothing."""
		build_pool_payload, _, _ = self._imports()
		m = _api_key_model(api_key="", enabled=1)
		settings = _make_settings_with_models([m])
		spec, api_keys, _ = build_pool_payload(settings)
		# The blank-key model must not have key_ref at all
		for entry in spec.get("models", []):
			self.assertNotIn("key_ref", entry, "blank api_key model must not emit key_ref in spec")

	# ------------------------------------------------------------------ #
	# Anthropic native-CLI credential envelope
	# ------------------------------------------------------------------ #

	def test_anthropic_subscription_rejects_a_non_setup_token_blob(self):
		"""Claude-plan rows cannot smuggle an API/OAuth token into the CLI path."""
		_, validate_models, _ = self._imports()
		acc = _account(
			upstream="anthropic",
			oauth_blob=json.dumps(
				{
					"type": "oauth",
					"provider": "anthropic",
					"credential_kind": "api_key",
					"access": "sk-ant-api03-not-a-setup-token",
				}
			),
		)
		m = _subscription_model(provider="anthropic", model="claude-opus-4-8", accounts=[acc])
		settings = _make_settings_with_models([m])
		errors = validate_models(settings)
		self.assertTrue(
			any("setup-token" in e.lower() or "credential" in e.lower() for e in errors),
			f"Expected a Claude setup-token envelope error, got: {errors}",
		)

	# ------------------------------------------------------------------ #
	# (i) Blank account_ref on subscription account
	# ------------------------------------------------------------------ #

	def test_blank_account_ref_on_subscription_is_a_validate_error(self):
		"""Enabled subscription account with blank account_ref → validate_models error."""
		_, validate_models, _ = self._imports()
		acc = _account(account_ref="")  # blank account_ref
		m = _subscription_model(accounts=[acc])
		settings = _make_settings_with_models([m])
		errors = validate_models(settings)
		self.assertTrue(
			any("account_ref" in e.lower() or "missing" in e.lower() for e in errors),
			f"Expected blank account_ref error, got: {errors}",
		)

	def test_blank_account_ref_does_not_write_empty_string_oauth_key(self):
		"""Enabled subscription account with blank account_ref must not produce oauth_blobs['']."""
		build_pool_payload, _, _ = self._imports()
		acc = _account(account_ref="", oauth_blob='{"token":"secret"}')
		m = _subscription_model(accounts=[acc])
		settings = _make_settings_with_models([m])
		_, _, oauth_blobs = build_pool_payload(settings)
		self.assertNotIn(
			"", oauth_blobs, "blank account_ref must NOT produce an empty-string key in oauth_blobs"
		)


# ---------------------------------------------------------------------------
# Task 3: E2E serialize → llm_proxy.validate tests
# (ported from test_jarvis_llm_pool.py — re-sourced from Jarvis Settings)
# ---------------------------------------------------------------------------

try:
	import llm_proxy as _llm_proxy_mod

	_HAS_LLM_PROXY = True
except ImportError:
	_HAS_LLM_PROXY = False


class TestPoolSerializeE2E(FrappeTestCase):
	"""E2E tests: build_pool_payload(settings) → PoolSpec → llm_proxy.validate → zero issues."""

	def _imports(self):
		from jarvis.jarvis.pool_serialize import build_pool_payload

		return build_pool_payload

	def _make_settings_dynamic_both_tiers(self):
		"""Settings with 1 strong + 1 cheap api_key model — routing_mode must stay dynamic."""
		strong = _api_key_model(
			model="gpt-4o",
			tier="strong",
			order=0,
			enabled=1,
			api_key="sk-strong",
			provider="openai_compat",
			base_url="https://api.openai.com",
		)
		cheap = _api_key_model(
			model="gpt-3.5-turbo",
			tier="cheap",
			order=1,
			enabled=1,
			api_key="sk-cheap",
			provider="openai_compat",
			base_url="https://api.openai.com",
		)
		settings = _make_settings_with_models([strong, cheap])
		return settings

	def _make_settings_two_strong(self):
		"""Settings with 2 strong api_key models — no cheap tier → routing_mode must fall back to failover."""
		m1 = _api_key_model(
			model="gpt-4o",
			tier="strong",
			order=0,
			enabled=1,
			api_key="sk-a",
			provider="openai_compat",
			base_url="https://api.openai.com",
		)
		m2 = _api_key_model(
			model="gpt-4-turbo",
			tier="strong",
			order=1,
			enabled=1,
			api_key="sk-b",
			provider="openai_compat",
			base_url="https://api.openai.com",
		)
		settings = _make_settings_with_models([m1, m2])
		return settings

	def test_e2e_dynamic_pool_with_both_tiers_validates_clean(self):
		"""1 cheap + 1 strong → routing_mode stays 'dynamic', classifier present, validate() clean."""
		import unittest

		if not _HAS_LLM_PROXY:
			raise unittest.SkipTest("llm_proxy not installed")

		from llm_proxy.schema import PoolSpec
		from llm_proxy.validate import validate

		build_pool_payload = self._imports()
		settings = self._make_settings_dynamic_both_tiers()
		spec, _, _ = build_pool_payload(settings)

		self.assertEqual(
			spec["routing_mode"], "dynamic", f"expected dynamic routing_mode, got {spec['routing_mode']}"
		)
		self.assertIn("classifier", spec, "classifier key must be present for dynamic routing")

		pool_spec = PoolSpec(**spec)
		issues = validate(pool_spec)
		self.assertEqual(issues, [], f"Expected zero validate issues, got: {issues}")

	def test_e2e_two_strong_pool_falls_back_to_failover_and_validates_clean(self):
		"""2 strong models (no cheap) → routing_mode falls back to 'failover', validate() clean."""
		import unittest

		if not _HAS_LLM_PROXY:
			raise unittest.SkipTest("llm_proxy not installed")

		from llm_proxy.schema import PoolSpec
		from llm_proxy.validate import validate

		build_pool_payload = self._imports()
		settings = self._make_settings_two_strong()
		spec, _, _ = build_pool_payload(settings)

		self.assertEqual(
			spec["routing_mode"], "failover", f"expected failover fallback, got {spec['routing_mode']}"
		)
		self.assertNotIn("classifier", spec, "classifier must NOT be emitted for failover mode")

		pool_spec = PoolSpec(**spec)
		issues = validate(pool_spec)
		self.assertEqual(issues, [], f"Expected zero validate issues, got: {issues}")


# ---------------------------------------------------------------------------
# Task 3 (RT3): unified on_update — direct-vs-proxy routing, legacy mirror,
# proxy_active/proxy_recommended derived fields, validate_models gate
# ---------------------------------------------------------------------------

# Import the snapshot/restore base class from the existing test module.
from jarvis.tests.test_settings_on_update import (
	_reset_settings,
	_SettingsSingletonTestCase,
)


def frappe_patch(target, **kwargs):
	"""Convenience wrapper around unittest.mock.patch for jarvis admin_client calls."""
	from unittest.mock import patch

	return patch(target, **kwargs)


def _add_model_row(
	settings,
	*,
	provider="openai_compat",
	model="gpt-4o",
	tier="strong",
	order=0,
	enabled=1,
	credential_type="api_key",
	api_key="sk-test-pool-key",
	base_url="https://api.openai.com",
	accounts=None,
):
	"""Append an in-memory model row to settings.models using frappe.new_doc."""
	row = frappe.new_doc("Jarvis LLM Pool Model")
	row.provider = provider
	row.model = model
	row.tier = tier
	row.order = order
	row.enabled = enabled
	row.credential_type = credential_type
	row.api_key = api_key
	row.base_url = base_url
	if accounts:
		row.accounts = accounts
	settings.append("models", row)


class _RT3SettingsTestCase(_SettingsSingletonTestCase):
	"""Extends snapshot/restore with models-table cleanup."""

	# Extra plain fields specific to RT3 that we snapshot/restore.
	_RT3_PLAIN_FIELDS = ("proxy_active", "proxy_recommended", "preset")

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		settings = frappe.get_single("Jarvis Settings")
		cls._rt3_snapshot = {f: settings.get(f) for f in cls._RT3_PLAIN_FIELDS}

	def setUp(self):
		super().setUp()
		# A Settings save that moves the primary model becomes a held switch
		# (admin-v2#629) and writes a real record into redis, which the SQL
		# rollback does not undo. Clear it before AND after every test so one
		# test's switch cannot park the next one's apply.
		from jarvis.chat import llm_switch

		llm_switch._reset_for_tests()
		self.addCleanup(llm_switch._reset_for_tests)

	@classmethod
	def tearDownClass(cls):
		try:
			settings = frappe.get_single("Jarvis Settings")
			for field, value in cls._rt3_snapshot.items():
				settings.db_set(field, value or "", update_modified=False)
			# Remove any models rows added by tests
			frappe.db.delete(
				"Jarvis LLM Pool Model", {"parenttype": "Jarvis Settings", "parent": "Jarvis Settings"}
			)
			frappe.db.commit()
		finally:
			super().tearDownClass()

	def _clear_models(self):
		frappe.db.delete(
			"Jarvis LLM Pool Model", {"parenttype": "Jarvis Settings", "parent": "Jarvis Settings"}
		)
		frappe.db.commit()


class TestRT3UnifiedOnUpdateRouting(_RT3SettingsTestCase):
	"""Task 3 (RT3): Verifies that on_update routes to the correct sync path
	based on the models table contents and preset.

	(a) 1 model, no preset → single-model creds path, proxy_active==0,
	    proxy_recommended==1
	(b) 2 models → proxy pool path, proxy_active==1, legacy llm_model mirrors
	    models[0]
	(c) validate_models errors → frappe.throw (ValidationError), NO sync called
	(d) 1 model + preset → proxy path, proxy_active==1
	"""

	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		frappe.db.commit()

	# ------------------------------------------------------------------ #
	# (a) 1 model, no preset → single-model creds path (direct)
	# ------------------------------------------------------------------ #

	def test_one_model_no_preset_routes_to_single_model_path(self):
		"""1 enabled model + no preset → single-model creds path (_enqueued_sync_via_admin),
		proxy_active==0, proxy_recommended==1."""
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			api_key="sk-direct-key",
			base_url="https://api.openai.com",
		)
		settings.preset = ""
		# Trigger a structural change so the single-model path fires.
		settings.llm_model = "gpt-4o"

		pool_sync_called = []

		with (
			frappe_patch(
				"jarvis.admin_client.post_update_llm_pool",
				side_effect=lambda **kw: pool_sync_called.append(kw) or {},
			),
			frappe_patch("jarvis.admin_client.post_update_llm_creds", return_value={"action": "restart"}),
		):
			settings.save()

		# proxy path must NOT have been called
		self.assertEqual(
			pool_sync_called, [], "proxy pool path must NOT be called when 1 model and no preset"
		)

		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(int(settings.proxy_active or 0), 0, "proxy_active must be 0 for 1 model / no preset")
		self.assertEqual(
			int(settings.proxy_recommended or 0),
			1,
			"proxy_recommended must be 1 (nudge to add a model/preset)",
		)

	# ------------------------------------------------------------------ #
	# (b) 2 models → proxy path, proxy_active==1, legacy mirror
	# ------------------------------------------------------------------ #

	def test_two_models_routes_to_proxy_path(self):
		"""2 enabled models → proxy pool path, proxy_active==1,
		legacy llm_model mirrors models[0].model, ALL legacy fields mirrored,
		AND get_password('llm_api_key') returns models[0]'s key (encrypted path)."""
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			api_key="sk-pool-key-1",
			base_url="https://api.openai.com",
		)
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-3.5-turbo",
			tier="cheap",
			order=1,
			api_key="sk-pool-key-2",
			base_url="https://api.openai.com",
		)
		settings.preset = ""

		pool_sync_called = []

		with (
			frappe_patch(
				"jarvis.admin_client.post_update_llm_pool",
				side_effect=lambda **kw: pool_sync_called.append(kw) or {"action": "pool_update"},
			),
			frappe_patch("jarvis.admin_client.post_update_llm_creds") as mock_creds,
		):
			settings.save()

		self.assertTrue(len(pool_sync_called) >= 1, "proxy pool path MUST be called when ≥2 enabled models")
		mock_creds.assert_not_called()

		settings = frappe.get_single("Jarvis Settings")
		# Two BYO api keys are a POOL (the /llm-pool push above proves the leg) but
		# an agent-DIRECT one: the fleet deploys no Bifrost/cliproxy sidecar, so
		# the derived proxy_active must stay 0.
		self.assertEqual(int(settings.proxy_active or 0), 0, "an all-api-key pool gets no proxy sidecar")
		# All legacy fields must mirror models[0].
		self.assertEqual(settings.llm_model, "gpt-4o", "legacy llm_model must mirror models[0].model")
		self.assertEqual(
			settings.llm_provider, "openai_compat", "legacy llm_provider must mirror models[0].provider"
		)
		self.assertEqual(
			settings.llm_base_url,
			"https://api.openai.com",
			"legacy llm_base_url must mirror models[0].base_url",
		)
		self.assertEqual(
			settings.llm_auth_mode, "api_key", "legacy llm_auth_mode must mirror models[0].credential_type"
		)
		# api_key must be stored encrypted, not plaintext — readable via get_password.
		recovered_key = settings.get_password("llm_api_key", raise_exception=False)
		self.assertEqual(
			recovered_key,
			"sk-pool-key-1",
			"get_password('llm_api_key') must return models[0]'s key after mirror",
		)

	# ------------------------------------------------------------------ #
	# (c) validate_models errors → ValidationError, NO sync called
	# ------------------------------------------------------------------ #

	def test_validate_models_errors_raise_before_sync(self):
		"""A model with blank api_key → validate_models returns errors →
		frappe.throw (ValidationError), no sync enqueued."""
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			api_key="",  # blank → validation error
			base_url="https://api.openai.com",
		)
		settings.preset = ""

		pool_sync_called = []
		creds_sync_called = []

		with (
			frappe_patch(
				"jarvis.admin_client.post_update_llm_pool",
				side_effect=lambda **kw: pool_sync_called.append(kw),
			),
			frappe_patch(
				"jarvis.admin_client.post_update_llm_creds",
				side_effect=lambda **kw: creds_sync_called.append(kw),
			),
		):
			with self.assertRaises(
				frappe.ValidationError,
				msg="frappe.throw must surface a clean ValidationError on blank api_key",
			):
				settings.save()

		self.assertEqual(pool_sync_called, [], "pool sync must NOT be called when validate_models has errors")
		self.assertEqual(
			creds_sync_called, [], "creds sync must NOT be called when validate_models has errors"
		)

	# ------------------------------------------------------------------ #
	# (d) 1 model + preset → proxy path, proxy_active==1
	# ------------------------------------------------------------------ #

	def test_one_model_with_preset_routes_to_proxy_path(self):
		"""1 model + preset → proxy path (proxy implied by preset), proxy_active==1."""
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			api_key="sk-preset-key",
			base_url="https://api.openai.com",
		)
		settings.preset = "Cost-saver"

		pool_sync_called = []

		with (
			frappe_patch(
				"jarvis.admin_client.post_update_llm_pool",
				side_effect=lambda **kw: pool_sync_called.append(kw) or {"action": "pool_update"},
			),
			frappe_patch("jarvis.admin_client.post_update_llm_creds") as mock_creds,
		):
			settings.save()

		self.assertTrue(len(pool_sync_called) >= 1, "proxy pool path MUST be called when 1 model + preset")
		mock_creds.assert_not_called()

		settings = frappe.get_single("Jarvis Settings")
		# A preset routes through /llm-pool (asserted above) but conjures no sidecar:
		# the single credential is still a BYO api key, so this renders agent-direct.
		self.assertEqual(int(settings.proxy_active or 0), 0, "an api-key preset pool gets no proxy sidecar")


class TestRT6LoneSubscriptionDirectLeg(_RT3SettingsTestCase):
	"""jarvis#715 step 3: THE DECISION at the seam where it becomes an admin
	call. A fresh lone renderable (openai) subscription must never reach
	``/llm-pool`` - no Bifrost/cliproxy push - and instead pushes its oauth
	blob + creds through the direct ``/llm-creds`` leg."""

	_EXTRA_FIELDS = ("llm_pool_synced_at", "llm_direct_synced_at", "llm_auth_mode")

	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		s = frappe.get_single("Jarvis Settings")
		self._extra_snapshot = {f: s.get(f) for f in self._EXTRA_FIELDS}
		s.db_set("preset", "", update_modified=False)
		s.db_set("routing_mode", "failover", update_modified=False)
		s.db_set("proxy_active", 0, update_modified=False)
		# The non-retroactivity gate: a FRESH connect has never synced via pool.
		s.db_set("llm_pool_synced_at", None, update_modified=False)
		s.db_set("llm_direct_synced_at", None, update_modified=False)
		frappe.db.commit()

	def tearDown(self):
		s = frappe.get_single("Jarvis Settings")
		for field, value in self._extra_snapshot.items():
			s.db_set(field, value, update_modified=False)
		frappe.db.commit()
		super().tearDown()

	@staticmethod
	def _lone_sub_payload(
		upstream="openai",
		agent_provider="openai",
		model="gpt-5.5",
		access="AT-direct",
		credential_kind="",
	):
		blob_data = {
			"type": "oauth",
			"provider": agent_provider,
			"access": access,
			"refresh": "RT-direct",
			# fleet's PUT /auth-profile schema is extra_forbidden - the push must
			# strip this, exactly like complete_paste_signin's direct_blob does.
			"id_token": "should-be-stripped",
		}
		if credential_kind:
			blob_data["credential_kind"] = credential_kind
		blob = json.dumps(blob_data)
		return [
			{
				# jarvis#756: the SPA's own validatePool gate refuses a
				# provider-less subscription row client-side, so a real save
				# always carries this - on_update mirrors it verbatim into
				# self.llm_provider, which admin's subscription_connect now
				# requires.
				"provider": agent_provider,
				"model": model,
				"tier": "cheap",
				"order": 0,
				"subscription": {
					"rotation": "sticky",
					"accounts": [
						{
							"upstream": upstream,
							"account_ref": "ACC_DIRECT_1",
							"label": "solo@example.com",
							"oauth_blob": blob,
						}
					],
				},
			}
		]

	def test_fresh_lone_openai_subscription_never_reaches_the_pool_push(self):
		from jarvis import onboarding
		from jarvis.jarvis.pool_serialize import compute_pool_mode

		pool_calls = []
		with (
			frappe_patch(
				"jarvis.admin_client.post_update_llm_pool",
				side_effect=lambda **kw: pool_calls.append(kw) or {"action": "pool_update"},
			),
			frappe_patch(
				"jarvis.admin_client.post_subscription_connect",
				return_value={"action": "restart", "status": "applied"},
			) as mock_connect,
		):
			out = onboarding.save_llm_pool(
				frappe.as_json(self._lone_sub_payload()),
				preset=None,
				routing_mode="failover",
			)

		# THE DECISION under test: the pool/proxy push is never reached.
		self.assertEqual(pool_calls, [], "a fresh lone renderable subscription must never push /llm-pool")
		self.assertEqual(out["mode"], "legacy", "no apply-operation descriptor on the direct leg")

		# ONE call now carries the oauth blob (id_token stripped), the
		# auth-profile provider, AND the catalog llm_provider admin's
		# subscription_connect cross-checks against it (jarvis#715 step 3,
		# point 4 - collapsed from two admin round trips into one call).
		# Admin does not declare api_key or auth_mode, so post_subscription_connect
		# does not send them - see test_admin_client.py for that body test.
		mock_connect.assert_called_once()
		provider, pushed_blob, llm_provider = mock_connect.call_args.args
		self.assertEqual(provider, "openai")
		self.assertEqual(llm_provider, "openai")
		self.assertNotIn("id_token", pushed_blob)
		self.assertEqual(pushed_blob.get("refresh"), "RT-direct")
		self.assertEqual(mock_connect.call_args.kwargs.get("model"), "gpt-5.5")

		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(int(settings.proxy_active or 0), 0, "no sidecar for a lone renderable subscription")
		self.assertFalse(compute_pool_mode(settings))
		self.assertIsNotNone(
			settings.llm_direct_synced_at,
			"a confirmed direct apply must stamp llm_direct_synced_at (is_ready_for_chat's gate)",
		)

	def test_lone_unrenderable_subscription_still_reaches_the_pool_push(self):
		"""xAI has no fleet-template arm on a sidecar tenant, so it must still take the pool
		leg - the seam-level counterpart to the compute_pool_mode unit test."""
		from jarvis import onboarding

		pool_calls = []
		with (
			frappe_patch(
				"jarvis.admin_client.post_update_llm_pool",
				side_effect=lambda **kw: pool_calls.append(kw) or {"action": "pool_update"},
			),
			frappe_patch("jarvis.admin_client.post_subscription_connect") as mock_connect,
		):
			out = onboarding.save_llm_pool(
				frappe.as_json(self._lone_sub_payload(upstream="xai", agent_provider="xai")),
				preset=None,
				routing_mode="failover",
			)

		self.assertTrue(len(pool_calls) >= 1, "a lone xAI subscription must still push /llm-pool")
		self.assertNotEqual(
			out.get("last_sync_status", ""), "", "the pool leg must have run and stamped a status"
		)
		mock_connect.assert_not_called()

	def test_lone_claude_subscription_uses_native_pool_wire_not_legacy_direct(self):
		"""Claude has no legacy /llm-creds renderer: its Claude-CLI marker and
		login-capture envelope must cross the pool seam even without sidecars."""
		from jarvis import onboarding

		pool_calls = []
		with (
			frappe_patch(
				"jarvis.admin_client.post_update_llm_pool",
				side_effect=lambda **kw: pool_calls.append(kw) or {"action": "pool_update"},
			),
			frappe_patch("jarvis.admin_client.post_subscription_connect") as mock_connect,
		):
			out = onboarding.save_llm_pool(
				frappe.as_json(
					self._lone_sub_payload(
						upstream="anthropic",
						agent_provider="anthropic",
						model="claude-opus-4-8",
						# _lone_sub_payload's shared blob shape carries "access"/"refresh"/
						# "id_token" for every upstream; validate_models's anthropic branch
						# only checks type/provider/credential_kind, so the extra (unused)
						# fields here are harmless - the browser sign-in blob itself never
						# has them (see the claude_cli_login tests above).
						access="unused-for-claude",
						credential_kind="claude_cli_login",
					)
				),
				preset=None,
				routing_mode="failover",
			)

		self.assertTrue(pool_calls, "a lone Claude subscription must push /llm-pool")
		self.assertEqual(pool_calls[0]["spec"]["models"][0]["provider"], "anthropic_cli")
		self.assertEqual(int(frappe.get_single("Jarvis Settings").proxy_active or 0), 0)
		self.assertNotEqual(out.get("last_sync_status", ""), "")
		mock_connect.assert_not_called()


class TestRT3LegacyNoModelsBackcompat(_RT3SettingsTestCase):
	"""Task 3 (RT3): Back-compat — tenant with NO models rows + no preset must
	route through the EXISTING single-model classify/sync path unchanged.
	"""

	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		frappe.db.commit()

	def test_no_models_no_preset_still_uses_single_model_path(self):
		"""Legacy tenant (no models table, no preset) saves exactly as today:
		_classify_llm_change → _sync_via_admin → /llm-creds."""
		settings = frappe.get_single("Jarvis Settings")
		# No models rows; trigger a single-model structural change.
		settings.llm_model = "kimi-k2.5"

		creds_sync_called = []
		pool_sync_called = []

		with (
			frappe_patch(
				"jarvis.admin_client.post_update_llm_creds",
				side_effect=lambda **kw: creds_sync_called.append(kw) or {"action": "restart"},
			),
			frappe_patch(
				"jarvis.admin_client.post_update_llm_pool",
				side_effect=lambda **kw: pool_sync_called.append(kw),
			),
		):
			settings.save()

		self.assertEqual(pool_sync_called, [], "proxy pool path must NOT be called when no models rows")
		self.assertTrue(
			len(creds_sync_called) >= 1, "single-model creds path MUST be called for legacy tenant"
		)


class TestRT3ProxyToDirectTransition(_RT3SettingsTestCase):
	"""Fix 2: proxy→direct transition test.

	A tenant that had ≥2 models (proxy_active=1) then drops to 1 model
	(no preset) must have proxy_active reset to 0 and proxy_recommended
	set to 1, and the single-model creds path must be taken (not proxy).
	"""

	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "", update_modified=False)
		# Simulate stale proxy_active=1 from a prior 2-model save.
		settings.db_set("proxy_active", 1, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		frappe.db.commit()

	def test_proxy_to_direct_resets_flags_and_takes_single_model_path(self):
		"""Start with proxy_active=1 (stale), save with 1 model + no preset:
		→ proxy_active==0, proxy_recommended==1, single-model creds path taken."""
		settings = frappe.get_single("Jarvis Settings")
		# Confirm the stale proxy_active state.
		self.assertEqual(int(settings.proxy_active or 0), 1, "pre-condition: proxy_active must start at 1")

		# Now configure a single model (no preset) — should trigger direct path.
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			api_key="sk-single-after-pool",
			base_url="https://api.openai.com",
		)
		settings.preset = ""

		pool_sync_called = []
		creds_sync_called = []

		with (
			frappe_patch(
				"jarvis.admin_client.post_update_llm_pool",
				side_effect=lambda **kw: pool_sync_called.append(kw),
			),
			frappe_patch(
				"jarvis.admin_client.post_update_llm_creds",
				side_effect=lambda **kw: creds_sync_called.append(kw) or {"action": "restart"},
			),
		):
			settings.save()

		# Proxy path must NOT have been called.
		self.assertEqual(
			pool_sync_called, [], "proxy pool path must NOT be called after transition to 1 model/no preset"
		)

		# Single-model path must have been taken (structural change fires restart).
		self.assertTrue(
			len(creds_sync_called) >= 1,
			"single-model creds path MUST be called after proxy→direct transition",
		)

		# Flags must be reset.
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(
			int(settings.proxy_active or 0),
			0,
			"proxy_active must be reset to 0 after transition to 1 model/no preset",
		)
		self.assertEqual(
			int(settings.proxy_recommended or 0),
			1,
			"proxy_recommended must be 1 when exactly 1 model is present",
		)


# ---------------------------------------------------------------------------
# Task 4 (RT4): sync hardening — worker re-reads at run time (dedup-safe)
# ---------------------------------------------------------------------------

from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
	_enqueued_sync_via_admin_pool,
)


class TestRT4PoolSyncReReadsAtRunTime(_RT3SettingsTestCase):
	"""Task 4 (RT4): The pool-sync worker must rebuild the payload from the
	CURRENT Jarvis Settings at run time rather than using the snapshot
	passed as job args.  This makes a fixed-job_id + deduplicate=True safe:
	a correction saved while the first job is still queued is naturally
	included when the job eventually executes.
	"""

	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		frappe.db.commit()

	# ------------------------------------------------------------------
	# (a) Worker pushes CURRENT settings, not a stale snapshot
	# ------------------------------------------------------------------

	def test_worker_pushes_current_settings_not_stale_snapshot(self):
		"""Simulate a 'correction' scenario:

		1. Save settings with model set A (model="gpt-4o").
		2. Before the queued job runs, update the DB to model set B
		   (model="gpt-3.5-turbo") — simulating a second save while the
		   first job is still pending.
		3. Run the worker directly (inline) with NO args.
		4. Assert the spec pushed to admin reflects set B (current DB),
		   not set A (original snapshot).
		"""
		from unittest.mock import patch

		# Step 1: save with model set A (2 models so proxy_active fires).
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			api_key="sk-set-a",
			base_url="https://api.openai.com",
		)
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-3.5-turbo",
			tier="cheap",
			order=1,
			api_key="sk-set-a-2",
			base_url="https://api.openai.com",
		)

		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			settings.save()

		# Step 2: simulate a correction — update model set in DB to set B
		# without triggering another enqueue (direct DB manipulation).
		frappe.db.delete(
			"Jarvis LLM Pool Model", {"parenttype": "Jarvis Settings", "parent": "Jarvis Settings"}
		)
		frappe.db.commit()

		# Insert set B: only one corrected model (strong only, different model name).
		fresh = frappe.get_single("Jarvis Settings")
		_add_model_row(
			fresh,
			provider="openai_compat",
			model="claude-3-5-sonnet",
			tier="strong",
			order=0,
			api_key="sk-set-b",
			base_url="https://api.anthropic.com",
		)
		_add_model_row(
			fresh,
			provider="openai_compat",
			model="claude-3-haiku",
			tier="cheap",
			order=1,
			api_key="sk-set-b-2",
			base_url="https://api.anthropic.com",
		)
		# Directly save model rows via the document's child table mechanism.
		for row in fresh.models:
			row.parent = "Jarvis Settings"
			row.parenttype = "Jarvis Settings"
			row.parentfield = "models"
			row.insert()
		frappe.db.commit()

		# Step 3: run the worker directly (no snapshot args — worker re-reads).
		pushed_specs = []

		with patch(
			"jarvis.admin_client.post_update_llm_pool",
			side_effect=lambda **kw: pushed_specs.append(kw) or {"action": "pool_update"},
		):
			_enqueued_sync_via_admin_pool()

		# Step 4: assert set B was pushed (model names from set B).
		self.assertTrue(pushed_specs, "post_update_llm_pool must have been called by the worker")
		pushed_models = pushed_specs[0]["spec"]["models"]
		pushed_model_names = {m["model"] for m in pushed_models}
		self.assertIn(
			"claude-3-5-sonnet",
			pushed_model_names,
			"worker must push CURRENT model set B (claude-3-5-sonnet), not stale set A (gpt-4o)",
		)
		self.assertNotIn("gpt-4o", pushed_model_names, "worker must NOT push stale snapshot model gpt-4o")

	# ------------------------------------------------------------------
	# (b) AdminRateLimitedError → terminal failure status (pool path)
	# ------------------------------------------------------------------

	def test_pool_sync_rate_limit_writes_terminal_failure_status(self):
		"""AdminRateLimitedError from post_update_llm_pool must write
		last_sync_status starting with 'failed: rate-limited' — matching
		the single-model path wording — so the UI poller stops spinning."""
		from unittest.mock import patch

		from jarvis.exceptions import AdminRateLimitedError

		# Save with 2 models so proxy_active=1 and last_sync_status is set to pending.
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			api_key="sk-rl-key-1",
			base_url="https://api.openai.com",
		)
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-3.5-turbo",
			tier="cheap",
			order=1,
			api_key="sk-rl-key-2",
			base_url="https://api.openai.com",
		)

		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			settings.save()

		# Now run the worker with a rate-limited admin response.
		err = AdminRateLimitedError("too many requests", retry_after_seconds=90)
		with patch("jarvis.admin_client.post_update_llm_pool", side_effect=err):
			_enqueued_sync_via_admin_pool()

		settings = frappe.get_single("Jarvis Settings")
		status = settings.last_sync_status or ""
		self.assertTrue(
			status.startswith("failed: rate-limited"),
			f"Expected last_sync_status to start with 'failed: rate-limited', got: {status!r}",
		)


# ---------------------------------------------------------------------------
# Task 5 (RT5): onboarding writes models[0] (table is the source of truth)
# ---------------------------------------------------------------------------


class TestRT5OnboardingWritesModelsRow(_RT3SettingsTestCase):
	"""Task 5 (RT5): save_llm_creds with auth_mode='api_key' must upsert
	Jarvis Settings.models[0] (table is source of truth) so that:

	(a) models[0] carries provider / model / base_url / credential_type='api_key'
	(b) get_password on the row returns the api_key (encrypted via on_update mirror)
	(c) legacy llm_provider / llm_model / llm_auth_mode are populated by the mirror
	(d) is_ready_for_chat() returns ready=True after save_llm_creds (api_key path)
	(e) auth_mode='oauth' is left on the legacy direct path (models table untouched)
	"""

	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		# Seed admin creds so is_ready_for_chat passes the signup gate.
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("jarvis_admin_api_key", "test-admin-key", update_modified=False)
		settings.db_set("preset", "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		frappe.db.commit()

	# ------------------------------------------------------------------
	# (a)+(b)+(c) models[0] row created with correct shape + encrypted key
	# ------------------------------------------------------------------

	def test_api_key_onboarding_upserts_models_row(self):
		"""save_llm_creds(auth_mode='api_key') must create models[0] with
		provider / model / base_url / credential_type='api_key' and the
		api_key retrievable via get_password on the row."""
		from unittest.mock import patch

		with patch("jarvis.admin_client.post_update_llm_creds", return_value={"action": "restart"}):
			from jarvis import onboarding

			onboarding.save_llm_creds(
				provider="openai_compat",
				model="gpt-4o",
				api_key="sk-onboard-test-key",
				base_url="https://api.openai.com",
				auth_mode="api_key",
			)

		settings = frappe.get_single("Jarvis Settings")
		models = settings.get("models") or []
		self.assertTrue(len(models) >= 1, "models table must have at least one row after api_key onboarding")

		row = models[0]
		self.assertEqual(
			row.provider, "openai_compat", "models[0].provider must match the onboarding provider"
		)
		self.assertEqual(row.model, "gpt-4o", "models[0].model must match the onboarding model")
		self.assertEqual(
			row.base_url, "https://api.openai.com", "models[0].base_url must match the onboarding base_url"
		)
		self.assertEqual(row.credential_type, "api_key", "models[0].credential_type must be 'api_key'")
		self.assertEqual(int(row.enabled or 0), 1, "models[0].enabled must be 1")
		self.assertEqual(int(row.order or 0), 0, "models[0].order must be 0")

		# api_key must be stored encrypted, readable via get_password.
		recovered = row.get_password("api_key", raise_exception=False)
		self.assertEqual(
			recovered,
			"sk-onboard-test-key",
			"models[0].get_password('api_key') must return the onboarding key",
		)

	# ------------------------------------------------------------------
	# (c) Legacy mirror fields are populated by on_update
	# ------------------------------------------------------------------

	def test_api_key_onboarding_mirrors_legacy_fields(self):
		"""After save_llm_creds(api_key), on_update must mirror models[0]
		into the legacy llm_provider / llm_model / llm_auth_mode / llm_api_key
		fields so existing downstream readers (chat worker, is_ready_for_chat)
		continue to work unchanged."""
		from unittest.mock import patch

		with patch("jarvis.admin_client.post_update_llm_creds", return_value={"action": "restart"}):
			from jarvis import onboarding

			onboarding.save_llm_creds(
				provider="openai_compat",
				model="gpt-4o-mini",
				api_key="sk-mirror-test",
				base_url="https://api.openai.com",
				auth_mode="api_key",
			)

		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(
			settings.llm_provider, "openai_compat", "llm_provider must be mirrored from models[0]"
		)
		self.assertEqual(settings.llm_model, "gpt-4o-mini", "llm_model must be mirrored from models[0]")
		self.assertEqual(
			settings.llm_auth_mode, "api_key", "llm_auth_mode must be mirrored as 'api_key' from models[0]"
		)
		recovered_key = settings.get_password("llm_api_key", raise_exception=False)
		self.assertEqual(
			recovered_key,
			"sk-mirror-test",
			"get_password('llm_api_key') must return the onboarding key via mirror",
		)

	# ------------------------------------------------------------------
	# (d) is_ready_for_chat returns ready after api_key onboarding
	# ------------------------------------------------------------------

	def test_api_key_onboarding_leaves_is_ready_for_chat_passing(self):
		"""is_ready_for_chat must return ready=True after a successful (confirmed,
		status=applied) api_key onboarding via save_llm_creds AND an explicit admin
		Ready verdict. A first-onboarding workspace has no established history, so
		the final managed gate really does ask admin - the test supplies the
		explicit Ready it needs and then proves that Ready earned the marker (D1
		cohort proof), rather than leaning on a fail-open the never-ready cohort no
		longer gets."""
		from unittest.mock import patch

		from jarvis import account

		with patch(
			"jarvis.admin_client.post_update_llm_creds",
			return_value={"action": "restart", "status": "applied"},
		):
			from jarvis import onboarding

			onboarding.save_llm_creds(
				provider="openai_compat",
				model="gpt-4o",
				api_key="sk-readiness-test",
				base_url="https://api.openai.com",
				auth_mode="api_key",
			)

		from jarvis.account import is_ready_for_chat

		# Fresh onboarding: nothing has confirmed this workspace before, so clear any
		# leftover marker and require admin to say Ready explicitly.
		frappe.db.set_value(
			"Jarvis Settings", "Jarvis Settings", "chat_was_ready_at", None, update_modified=False
		)
		frappe.db.commit()
		account._bust_chat_gate()
		with patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}):
			result = is_ready_for_chat()
		self.assertTrue(
			result.get("ready"),
			f"is_ready_for_chat must return ready=True after api_key onboarding; got: {result}",
		)
		self.assertIsNone(
			result.get("reason"), f"reason must be None when ready; got: {result.get('reason')!r}"
		)
		self.assertTrue(
			account._settings_raw(("chat_was_ready_at",)).get("chat_was_ready_at"),
			"an explicit admin Ready must earn the established marker",
		)
		account._bust_chat_gate()

	def test_api_key_first_apply_still_applying_is_not_ready(self):
		"""Round-4 review R4-P0-6 / P1-10: a FIRST direct apply that admin returns
		as status="applying" (busy lock / timeout / CAS refusal) must NOT open
		chat — local key/provider/model presence alone is config intent, not proof
		the container received the creds. Gated on the durable llm_direct_synced_at
		marker, which is stamped only on a confirmed status=applied."""
		from unittest.mock import patch

		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_direct_synced_at", None, update_modified=False)
		frappe.db.commit()
		# get_connection must be pinned not-Ready: the applying path now runs the
		# in-job convergence probe, and an unmocked call could reach a live admin.
		with (
			patch(
				"jarvis.admin_client.post_update_llm_creds",
				return_value={"action": "restart", "status": "applying"},
			),
			patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Configuring"}),
		):
			from jarvis import onboarding

			onboarding.save_llm_creds(
				provider="openai_compat",
				model="gpt-4o",
				api_key="sk-never-confirmed",
				base_url="https://api.openai.com",
				auth_mode="api_key",
			)
		from jarvis.account import is_ready_for_chat

		settings = frappe.get_single("Jarvis Settings")
		self.assertIsNone(settings.llm_direct_synced_at, "an 'applying' first apply is not confirmed")
		result = is_ready_for_chat()
		self.assertFalse(
			result.get("ready"), f"a never-confirmed direct tenant must not be chat-ready; got: {result}"
		)
		self.assertEqual(result.get("reason"), "llm_provisioning")

	def test_api_key_first_apply_applying_then_ready_converges_and_stamps_marker(self):
		"""The direct analogue of the pool convergence test: an 'applying' first
		direct apply whose in-job probe finds admin already Ready must stamp
		llm_direct_synced_at (via _stamp_converged_ok) and open chat — without
		this a converged-via-reconcile direct tenant would be stranded at
		llm_provisioning forever (an 'ok' status stops every later reconcile)."""
		from unittest.mock import patch

		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_direct_synced_at", None, update_modified=False)
		frappe.db.commit()
		with (
			patch(
				"jarvis.admin_client.post_update_llm_creds",
				return_value={"action": "restart", "status": "applying"},
			),
			patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}),
		):
			from jarvis import onboarding

			onboarding.save_llm_creds(
				provider="openai_compat",
				model="gpt-4o",
				api_key="sk-converges",
				base_url="https://api.openai.com",
				auth_mode="api_key",
			)
		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(
			settings.llm_direct_synced_at,
			"convergence to chat_readiness Ready must stamp llm_direct_synced_at",
		)
		self.assertTrue(
			(settings.last_sync_status or "").startswith("ok"),
			f"a converged apply must read ok; got {settings.last_sync_status!r}",
		)
		from jarvis import account
		from jarvis.account import is_ready_for_chat

		# The final managed gate is a fresh admin question (the convergence probe
		# above was inside the save's own mock scope). This is still first
		# onboarding, so admin must say Ready explicitly for the gate to open.
		account._bust_chat_gate()
		with patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}):
			self.assertTrue(is_ready_for_chat().get("ready"), "a converged first direct apply must open chat")
		account._bust_chat_gate()

	def test_established_direct_tenant_stays_ready_through_resave_pending(self):
		"""An already-confirmed direct tenant keeps chatting on its previous key
		while a re-save is transiently 'applying' AND the control plane is briefly
		unreachable. Establishedness is proven with the explicit chat_was_ready_at
		marker (D1's cohort proof), not inferred - so the admin-outage fail-open
		policy is what this exercises, exactly the intended established behaviour."""
		from unittest.mock import patch

		from jarvis import account
		from jarvis.account import is_ready_for_chat

		settings = frappe.get_single("Jarvis Settings")
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			_PENDING_APPLYING_STATUS,
		)

		settings.db_set(
			{
				"llm_auth_mode": "api_key",
				"llm_provider": "openai_compat",
				"llm_model": "gpt-4o",
				"proxy_active": 0,
				"llm_direct_synced_at": frappe.utils.now(),
				"last_sync_status": _PENDING_APPLYING_STATUS,
				# The established-cohort proof. Left unbound (anchor cleared, in case a
				# sibling test earned one) so the presence rule applies; the point here
				# is the outage policy, not the authority fence, which has its own
				# dedicated tests in test_account.
				"chat_was_ready_at": "2026-01-01 00:00:00",
				"chat_ready_authority": "",
			},
			update_modified=False,
		)
		settings.db_set("llm_api_key", "sk-established")
		frappe.db.commit()
		account._bust_chat_gate()
		with patch("jarvis.admin_client.get_connection", side_effect=Exception("admin outage")):
			self.assertTrue(
				is_ready_for_chat().get("ready"),
				"an established direct tenant must stay ready through a pending re-save + admin outage",
			)
		account._bust_chat_gate()

	# ------------------------------------------------------------------
	# (e) OAuth mode leaves the models table untouched
	# ------------------------------------------------------------------

	def test_oauth_mode_does_not_write_models_row(self):
		"""save_llm_creds(auth_mode='oauth') must NOT write to the models
		table — direct-OAuth single-model uses the legacy field path."""
		from unittest.mock import patch

		# Pre-condition: no models rows.
		settings = frappe.get_single("Jarvis Settings")
		initial_count = len(settings.get("models") or [])
		# The comment above states this pre-condition; assert it rather than
		# assume it - if rows already existed the assertions below could pass
		# for the wrong reason.
		self.assertEqual(initial_count, 0)

		with patch("jarvis.admin_client.post_update_llm_creds", return_value={"action": "restart"}):
			from jarvis import onboarding

			onboarding.save_llm_creds(
				provider="OpenAI",
				model="gpt-4o",
				api_key="",
				base_url="",
				auth_mode="oauth",
			)

		settings = frappe.get_single("Jarvis Settings")
		final_count = len(settings.get("models") or [])
		self.assertEqual(final_count, 0, "oauth mode must leave the models table empty (0 rows)")

	# ------------------------------------------------------------------
	# (f) OAuth mode with multi-model pool raises error (data-loss guard)
	# ------------------------------------------------------------------

	def test_oauth_mode_with_multi_model_pool_raises_error(self):
		"""save_llm_creds(auth_mode='oauth') with ≥2 enabled models must raise
		frappe.ValidationError and NOT clear the models table (data-loss guard)."""
		from unittest.mock import patch

		# Pre-condition: configure a multi-model pool with 2 enabled models.
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			enabled=1,
			api_key="sk-pool-key-1",
			base_url="https://api.openai.com",
		)
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-3.5-turbo",
			tier="cheap",
			order=1,
			enabled=1,
			api_key="sk-pool-key-2",
			base_url="https://api.openai.com",
		)
		settings.save()

		# Confirm 2 models exist before attempting OAuth switch.
		settings = frappe.get_single("Jarvis Settings")
		pre_count = len(settings.get("models") or [])
		self.assertEqual(pre_count, 2, "pre-condition: must have 2 enabled models")

		# Attempt to switch to OAuth with the multi-model pool in place.
		# This must raise ValidationError and NOT clear the models table.
		with patch("jarvis.admin_client.post_update_llm_creds", return_value={"action": "restart"}):
			from jarvis import onboarding

			with self.assertRaises(frappe.ValidationError) as ctx:
				onboarding.save_llm_creds(
					provider="OpenAI",
					model="gpt-4o",
					api_key="",
					base_url="",
					auth_mode="oauth",
				)

		# Assert the error message is clear about the guard.
		error_msg = str(ctx.exception)
		self.assertIn(
			"exactly one ai model",
			error_msg.lower(),
			f"Error message must mention the one-model limit; got: {error_msg}",
		)
		self.assertIn(
			"keep only one",
			error_msg.lower(),
			f"Error message must mention removing models; got: {error_msg}",
		)

		# Assert the models table was NOT cleared.
		settings = frappe.get_single("Jarvis Settings")
		post_count = len(settings.get("models") or [])
		self.assertEqual(post_count, 2, "models table must NOT be cleared when guard is triggered")


# ---------------------------------------------------------------------------
# FT1: Migration patch tests — v1_seed_llm_models.py
#
# TDD RED→GREEN tests for the deploy-blocker fix:
#   (a) oauth-mode tenant → execute() must NOT raise, models stays empty
#   (b) blank-key api_key tenant → execute() must NOT raise, models stays empty
#   (c) api_key tenant WITH a key → execute() seeds models[0]
#   (d) no admin/network sync is enqueued during migrate
# ---------------------------------------------------------------------------


class TestFT1MigrationPatch(_RT3SettingsTestCase):
	"""FT1: Verify v1_seed_llm_models.execute() is safe for all credential modes.

	The patch must:
	- NOT raise for oauth/subscription tenants (legacy path, models stays empty)
	- NOT raise for blank-key api_key tenants (models stays empty)
	- Seed models[0] only for api_key tenants with a non-blank key
	- NOT enqueue an admin sync (no network calls during bench migrate)
	"""

	def setUp(self):
		super().setUp()
		self._clear_models()
		# Clean state: no models, no preset
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		settings.db_set("llm_provider", "", update_modified=False)
		settings.db_set("llm_model", "", update_modified=False)
		settings.db_set("llm_base_url", "", update_modified=False)
		settings.db_set("llm_auth_mode", "", update_modified=False)
		# Clear llm_api_key from both __Auth (encrypted) and tabSingles (plaintext).
		# tabSingles may store a non-masked value if legacy code wrote it directly;
		# db_set("", ...) clears it so get_password() returns "" in the next test.
		settings.db_set("llm_api_key", "", update_modified=False)
		from frappe.utils.password import remove_encrypted_password

		try:
			remove_encrypted_password("Jarvis Settings", "Jarvis Settings", "llm_api_key")
		except Exception:
			pass
		frappe.db.commit()

	def _set_legacy_fields(
		self,
		*,
		llm_model,
		llm_auth_mode,
		llm_api_key=None,
		llm_provider="OpenAI",
		llm_base_url="https://api.openai.com",
	):
		"""Seed the legacy single-model fields (without triggering on_update)."""
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_model", llm_model, update_modified=False)
		settings.db_set("llm_auth_mode", llm_auth_mode, update_modified=False)
		settings.db_set("llm_provider", llm_provider, update_modified=False)
		settings.db_set("llm_base_url", llm_base_url, update_modified=False)
		if llm_api_key:
			from frappe.utils.password import set_encrypted_password

			set_encrypted_password(
				"Jarvis Settings",
				"Jarvis Settings",
				llm_api_key,
				"llm_api_key",
			)
		frappe.db.commit()

	# ------------------------------------------------------------------ #
	# (a) oauth-mode tenant → execute() must NOT raise, models stays empty
	# ------------------------------------------------------------------ #

	def test_oauth_tenant_patch_does_not_raise_and_leaves_models_empty(self):
		"""FT1(a): oauth-mode tenant: execute() must NOT raise, models stays empty."""
		from unittest.mock import patch as mock_patch

		self._set_legacy_fields(
			llm_model="gpt-4o",
			llm_auth_mode="oauth",
			llm_api_key=None,
		)

		with (
			mock_patch("jarvis.admin_client.post_update_llm_creds") as mock_creds,
			mock_patch("jarvis.admin_client.post_update_llm_pool") as mock_pool,
		):
			try:
				import importlib

				from jarvis.patches import v1_seed_llm_models

				importlib.reload(v1_seed_llm_models)
				v1_seed_llm_models.execute()
			except Exception as exc:
				self.fail(f"v1_seed_llm_models.execute() raised for oauth tenant: {exc}")

		settings = frappe.get_single("Jarvis Settings")
		models = settings.get("models") or []
		self.assertEqual(len(models), 0, "oauth tenant: models must stay empty after migration patch")

		# No admin sync must be enqueued
		mock_creds.assert_not_called()
		mock_pool.assert_not_called()

	# ------------------------------------------------------------------ #
	# (b) subscription-mode tenant → execute() must NOT raise, models empty
	# ------------------------------------------------------------------ #

	def test_subscription_tenant_patch_does_not_raise_and_leaves_models_empty(self):
		"""FT1(a-sub): subscription-mode tenant: execute() must NOT raise, models stays empty."""
		from unittest.mock import patch as mock_patch

		self._set_legacy_fields(
			llm_model="gpt-4o",
			llm_auth_mode="subscription",
			llm_api_key=None,
		)

		with (
			mock_patch("jarvis.admin_client.post_update_llm_creds") as mock_creds,
			mock_patch("jarvis.admin_client.post_update_llm_pool") as mock_pool,
		):
			try:
				import importlib

				from jarvis.patches import v1_seed_llm_models

				importlib.reload(v1_seed_llm_models)
				v1_seed_llm_models.execute()
			except Exception as exc:
				self.fail(f"v1_seed_llm_models.execute() raised for subscription tenant: {exc}")

		settings = frappe.get_single("Jarvis Settings")
		models = settings.get("models") or []
		self.assertEqual(len(models), 0, "subscription tenant: models must stay empty after migration patch")

		mock_creds.assert_not_called()
		mock_pool.assert_not_called()

	# ------------------------------------------------------------------ #
	# (b) blank-key api_key tenant → execute() must NOT raise, models empty
	# ------------------------------------------------------------------ #

	def test_blank_key_api_key_tenant_patch_does_not_raise_and_leaves_models_empty(self):
		"""FT1(b): blank-key api_key tenant: execute() must NOT raise, models stays empty."""
		from unittest.mock import patch as mock_patch

		# api_key mode but NO key set (llm_api_key blank/absent)
		self._set_legacy_fields(
			llm_model="gpt-4o",
			llm_auth_mode="api_key",
			llm_api_key=None,  # blank
		)

		with (
			mock_patch("jarvis.admin_client.post_update_llm_creds") as mock_creds,
			mock_patch("jarvis.admin_client.post_update_llm_pool") as mock_pool,
		):
			try:
				import importlib

				from jarvis.patches import v1_seed_llm_models

				importlib.reload(v1_seed_llm_models)
				v1_seed_llm_models.execute()
			except Exception as exc:
				self.fail(f"v1_seed_llm_models.execute() raised for blank-key api_key tenant: {exc}")

		settings = frappe.get_single("Jarvis Settings")
		models = settings.get("models") or []
		self.assertEqual(
			len(models), 0, "blank-key api_key tenant: models must stay empty after migration patch"
		)

		mock_creds.assert_not_called()
		mock_pool.assert_not_called()

	# ------------------------------------------------------------------ #
	# (c) api_key tenant WITH key → execute() seeds models[0]
	# ------------------------------------------------------------------ #

	def test_api_key_tenant_with_key_patch_seeds_models_row(self):
		"""FT1(c): api_key tenant with non-blank key: execute() seeds models[0]."""
		from unittest.mock import patch as mock_patch

		self._set_legacy_fields(
			llm_model="gpt-4o",
			llm_auth_mode="api_key",
			llm_api_key="sk-migrate-test-key-xyz",
			llm_provider="OpenAI",
			llm_base_url="https://api.openai.com",
		)

		with (
			mock_patch("jarvis.admin_client.post_update_llm_creds", return_value={"action": "restart"}),
			mock_patch("jarvis.admin_client.post_update_llm_pool") as mock_pool,
		):
			import importlib

			from jarvis.patches import v1_seed_llm_models

			importlib.reload(v1_seed_llm_models)
			v1_seed_llm_models.execute()

		settings = frappe.get_single("Jarvis Settings")
		models = settings.get("models") or []
		self.assertEqual(
			len(models), 1, "api_key tenant with key: must have exactly 1 model row after migration"
		)

		row = models[0]
		self.assertEqual(row.credential_type, "api_key", "seeded row credential_type must be 'api_key'")
		self.assertEqual(row.model, "gpt-4o", "seeded row model must match legacy llm_model")
		self.assertEqual(int(row.enabled or 0), 1, "seeded row must be enabled")

		# Pool sync must NOT have been called (1 model → single-model path, not proxy)
		mock_pool.assert_not_called()

	# ------------------------------------------------------------------ #
	# (c-idempotent) second execute() with existing models → no-op
	# ------------------------------------------------------------------ #

	def test_api_key_patch_is_idempotent_when_models_already_seeded(self):
		"""FT1(c-idempotent): second execute() when models already exist → no-op (no duplicate rows)."""
		from unittest.mock import patch as mock_patch

		self._set_legacy_fields(
			llm_model="gpt-4o",
			llm_auth_mode="api_key",
			llm_api_key="sk-idempotent-key",
		)

		with mock_patch("jarvis.admin_client.post_update_llm_creds", return_value={"action": "restart"}):
			import importlib

			from jarvis.patches import v1_seed_llm_models

			importlib.reload(v1_seed_llm_models)
			v1_seed_llm_models.execute()

		# Run again — must not add a second row
		with mock_patch("jarvis.admin_client.post_update_llm_creds", return_value={"action": "restart"}):
			importlib.reload(v1_seed_llm_models)
			v1_seed_llm_models.execute()

		settings = frappe.get_single("Jarvis Settings")
		models = settings.get("models") or []
		self.assertEqual(len(models), 1, "idempotent: second execute() must NOT add a duplicate row")

	# ------------------------------------------------------------------ #
	# (d) no admin sync enqueued during migrate
	# ------------------------------------------------------------------ #

	def test_migrate_does_not_enqueue_admin_sync_for_api_key_tenant(self):
		"""FT1(d): During migrate, execute() must NOT enqueue an admin sync call.

		The in_llm_migrate flag (or equivalent) must suppress the sync enqueue
		so that bench migrate does not make per-tenant admin/network calls.
		"""
		from unittest.mock import patch as mock_patch

		self._set_legacy_fields(
			llm_model="gpt-4o",
			llm_auth_mode="api_key",
			llm_api_key="sk-no-sync-test",
			llm_provider="OpenAI",
			llm_base_url="https://api.openai.com",
		)

		enqueued_calls = []

		def capture_enqueue(*args, **kwargs):
			# Capture any enqueue calls
			method = args[0] if args else kwargs.get("method", "")
			if "sync" in str(method).lower() or "admin" in str(method).lower():
				enqueued_calls.append({"method": method, "kwargs": kwargs})
			# Still call original but prevent actual network calls
			return None

		with (
			mock_patch("frappe.enqueue", side_effect=capture_enqueue),
			mock_patch("jarvis.admin_client.post_update_llm_creds") as mock_creds,
			mock_patch("jarvis.admin_client.post_update_llm_pool") as mock_pool,
		):
			import importlib

			from jarvis.patches import v1_seed_llm_models

			importlib.reload(v1_seed_llm_models)
			v1_seed_llm_models.execute()

		# No admin sync must be enqueued during migration
		self.assertEqual(
			enqueued_calls,
			[],
			f"execute() must NOT enqueue any admin sync during migrate; got: {enqueued_calls}",
		)
		mock_creds.assert_not_called()
		mock_pool.assert_not_called()


# ---------------------------------------------------------------------------
# FT2: validate-vs-mirror timing
# ---------------------------------------------------------------------------


class TestFT2ValidateMirrorTiming(_RT3SettingsTestCase):
	"""FT2: before_validate mirrors models[0] so validate() sees fresh values."""

	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		settings.db_set("jarvis_admin_api_key", "test-admin-key-ft2", update_modified=False)
		frappe.db.commit()

	def test_table_api_key_rotation_enqueues_reload(self):
		"""Changing only the table row's api_key → a credential sync (reload or restart) is enqueued.

		'reload' calls post_rotate_llm_secret; 'restart' calls post_update_llm_creds.
		Either is acceptable — what matters is that an admin sync fires.
		"""
		from unittest.mock import patch

		# First, set up with initial key.
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			api_key="sk-initial-key",
			base_url="https://api.openai.com",
		)
		settings.preset = ""

		with (
			patch("jarvis.admin_client.post_update_llm_creds", return_value={"action": "restart"}),
			patch("jarvis.admin_client.post_rotate_llm_secret", return_value={"action": "reload"}),
		):
			settings.save()

		frappe.db.commit()

		# Now rotate the key only in the table row (not in the legacy field).
		settings = frappe.get_single("Jarvis Settings")
		# Update the model row's api_key
		for row in settings.models:
			if row.model == "gpt-4o":
				row.api_key = "sk-rotated-key"
		# Do NOT touch legacy llm_api_key — before_validate should mirror it.

		creds_calls = []
		rotate_calls = []
		with (
			patch(
				"jarvis.admin_client.post_update_llm_creds",
				side_effect=lambda **kw: creds_calls.append(kw) or {"action": "restart"},
			),
			patch(
				"jarvis.admin_client.post_rotate_llm_secret",
				side_effect=lambda **kw: rotate_calls.append(kw) or {"action": "reload"},
			),
		):
			settings.save()

		# Some admin call (reload or restart) must have been made.
		total_calls = len(creds_calls) + len(rotate_calls)
		self.assertTrue(
			total_calls >= 1,
			"A credential sync (reload or restart) must be enqueued when table api_key rotates",
		)

	def test_fresh_tenant_no_preseeded_key_can_save(self):
		"""Fresh tenant: no llm_api_key in DB, save with model row having api_key → no ValidationError."""
		from unittest.mock import patch

		# Ensure no llm_api_key in DB.
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_api_key", "", update_modified=False)
		from frappe.utils.password import remove_encrypted_password

		try:
			remove_encrypted_password("Jarvis Settings", "Jarvis Settings", "llm_api_key")
		except Exception:
			pass
		frappe.db.commit()

		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			api_key="sk-fresh-tenant-key",
			base_url="https://api.openai.com",
		)
		settings.preset = ""

		with patch("jarvis.admin_client.post_update_llm_creds", return_value={"action": "restart"}):
			try:
				settings.save()
			except frappe.ValidationError as exc:
				self.fail(f"Fresh tenant save raised ValidationError unexpectedly: {exc}")

	def test_proxy_active_pool_is_ready_for_chat(self):
		"""Pool mode + an APPLIED pool (status ok) → ready.

		Being a pool alone no longer suffices: it is config intent, committed
		at save time BEFORE the async sync runs. Evidence of a successful
		apply (llm_pool_synced_at, or an 'ok' status for tenants provisioned
		before that marker existed) is what opens the gate.
		"""
		from unittest.mock import patch

		# Pool mode is DERIVED from models[]: seed real rows rather than leaning on a
		# forced flag (or on rows an earlier test in this class happened to leave).
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(settings, provider="openai", model="gpt-4o", order=0, api_key="sk-ft2-a")
		_add_model_row(settings, provider="openai", model="gpt-4-turbo", order=1, api_key="sk-ft2-b")
		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			settings.save()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_oauth_connected_at", None, update_modified=False)
		settings.db_set("llm_pool_synced_at", frappe.utils.now(), update_modified=False)
		settings.db_set("chat_was_ready_at", None, update_modified=False)
		frappe.db.commit()

		from jarvis import account
		from jarvis.account import is_ready_for_chat

		# An applied pool passes the local pool gate and reaches the final managed
		# gate; with no established history it asks admin, which says Ready here.
		account._bust_chat_gate()
		with patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}):
			result = is_ready_for_chat()
		self.assertTrue(
			result.get("ready"),
			f"an applied pool must make is_ready_for_chat return ready=True; got: {result}",
		)
		account._bust_chat_gate()


# ---------------------------------------------------------------------------
# FT3: empty/invalid pool guards
# ---------------------------------------------------------------------------


class TestFT3EmptyPoolGuards(_RT3SettingsTestCase):
	"""FT3: Guards against empty/stale-preset pool pushes."""

	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		frappe.db.commit()

	def test_preset_with_zero_enabled_models_raises_validation(self):
		"""preset set + all models disabled → ValidationError with 'at least 1' in message."""
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			api_key="sk-disabled-key",
			base_url="https://api.openai.com",
			enabled=0,
		)  # disabled!
		settings.preset = "Cost-saver"

		with self.assertRaises(frappe.ValidationError) as ctx:
			settings.save()

		error_msg = str(ctx.exception)
		self.assertIn("at least 1", error_msg.lower(), f"Error must mention 'at least 1'; got: {error_msg}")

	def test_oauth_save_llm_creds_clears_preset(self):
		"""save_llm_creds(auth_mode='oauth') clears preset."""
		from unittest.mock import patch

		# Set a preset first.
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "Cost-saver", update_modified=False)
		frappe.db.commit()

		with patch("jarvis.admin_client.post_update_llm_creds", return_value={"action": "restart"}):
			from jarvis import onboarding

			onboarding.save_llm_creds(
				provider="OpenAI",
				model="gpt-4o",
				api_key="",
				base_url="",
				auth_mode="oauth",
			)

		settings = frappe.get_single("Jarvis Settings")
		preset_val = settings.get("preset") or ""
		self.assertEqual(
			preset_val, "", f"preset must be cleared after oauth save_llm_creds; got: {preset_val!r}"
		)

	def test_pool_worker_skips_push_when_no_longer_proxy_valid(self):
		"""Worker re-validates at run time: if no models left → skips push, sets 'skipped' status."""
		from unittest.mock import patch

		# Set up pool-valid state (2 models).
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			api_key="sk-worker-key-1",
			base_url="https://api.openai.com",
		)
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-3.5-turbo",
			tier="cheap",
			order=1,
			api_key="sk-worker-key-2",
			base_url="https://api.openai.com",
		)
		settings.preset = ""

		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			settings.save()

		frappe.db.commit()

		# Now delete models directly so worker sees 0 models.
		frappe.db.delete(
			"Jarvis LLM Pool Model", {"parenttype": "Jarvis Settings", "parent": "Jarvis Settings"}
		)
		frappe.db.commit()

		# Run worker — it should skip, NOT call post_update_llm_pool.
		pool_sync_called = []
		with patch(
			"jarvis.admin_client.post_update_llm_pool",
			side_effect=lambda **kw: pool_sync_called.append(kw) or {"action": "pool_update"},
		):
			_enqueued_sync_via_admin_pool()

		self.assertEqual(
			pool_sync_called,
			[],
			"post_update_llm_pool must NOT be called when models deleted before worker runs",
		)

		settings = frappe.get_single("Jarvis Settings")
		status = settings.last_sync_status or ""
		self.assertIn("skipped", status.lower(), f"last_sync_status must contain 'skipped'; got: {status!r}")


# ---------------------------------------------------------------------------
# FT4: password masking + blob shape
# ---------------------------------------------------------------------------


class TestFT4PasswordMaskingAndBlobShape(FrappeTestCase):
	"""FT4: Password masking and oauth_blob shape validation."""

	def test_resave_db_backed_subscription_tenant_does_not_raise_malformed_blob(self):
		"""Re-reading a DB-backed subscription account's oauth_blob (masked) and
		running validate_models must NOT produce a 'malformed' error."""
		from jarvis.jarvis.pool_serialize import validate_models

		# Build in-memory account with oauth_blob set (simulating a DB-backed row
		# where the field is readable via _get_password which returns the real value).
		acc = frappe._dict(
			upstream="openai",
			account_ref="ACC_MASKED_001",
			label="test@example.com",
			oauth_blob='{"token": "real_value", "refresh": "abc"}',
		)
		m = _subscription_model(accounts=[acc])
		settings = _make_settings_with_models([m])

		# Should not produce a 'malformed' error.
		errors = validate_models(settings)
		malformed_errors = [e for e in errors if "malformed" in e.lower()]
		self.assertEqual(
			malformed_errors, [], f"No malformed errors expected for valid oauth_blob; got: {errors}"
		)

	def test_non_dict_blob_is_rejected(self):
		"""oauth_blob that parses to a list → validate_models returns error containing 'dict' or 'object'."""
		from jarvis.jarvis.pool_serialize import validate_models

		acc = frappe._dict(
			upstream="openai",
			account_ref="ACC_LIST_BLOB",
			label="test@example.com",
			oauth_blob="[1, 2, 3]",  # list, not dict
		)
		m = _subscription_model(accounts=[acc])
		settings = _make_settings_with_models([m])

		errors = validate_models(settings)
		self.assertTrue(
			any("dict" in e.lower() or "object" in e.lower() for e in errors),
			f"Expected error about non-dict blob; got: {errors}",
		)

	def test_get_password_does_not_collapse_decrypt_error_to_blank(self):
		"""_get_password must propagate when the field is non-empty but get_password raises."""
		from unittest.mock import MagicMock

		from jarvis.jarvis.pool_serialize import _get_password

		# Simulate a doc whose get_password raises even though the field has content.
		doc = MagicMock()
		doc.get_password.side_effect = Exception("decryption failed")
		doc.oauth_blob = "masked_value"  # non-empty field
		doc.get = MagicMock(return_value="masked_value")

		with self.assertRaises(Exception):
			_get_password(doc, "oauth_blob")


# ---------------------------------------------------------------------------
# FT5: chat-worker pool-awareness + routing_mode + worker error
# ---------------------------------------------------------------------------


class TestFT5ChatWorkerPoolAwareness(_RT3SettingsTestCase):
	"""FT5: Chat worker pool-awareness and routing_mode field."""

	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		frappe.db.commit()

	def _make_conv(self, model_override=""):
		"""Make a minimal conversation-like object."""
		return frappe._dict(model_override=model_override)

	def _save_pool(self, models_list):
		"""Persist model rows to DB and let on_update derive the mode flags.

		Deliberately does NOT force proxy_active: the flag is DERIVED, and forcing
		it hid exactly the defect these tests now cover (an all-api-key pool has no
		sidecar, so proxy_active must land on 0).
		"""
		from unittest.mock import patch

		settings = frappe.get_single("Jarvis Settings")
		for m in models_list:
			_add_model_row(settings, **m)
		# Save with admin calls mocked so the model rows are persisted to DB.
		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			settings.save()
		frappe.db.commit()

	def _pool_of_two(self):
		"""Two BYO api keys: a pool, but an agent-DIRECT one (no sidecar)."""
		self._save_pool(
			[
				{
					"provider": "openai_compat",
					"model": "gpt-4o",
					"tier": "strong",
					"order": 0,
					"api_key": "sk-p1",
				},
				{
					"provider": "openai_compat",
					"model": "gpt-3.5-turbo",
					"tier": "cheap",
					"order": 1,
					"api_key": "sk-p2",
				},
			]
		)

	def _pool_with_subscription(self):
		"""An api key + a chat subscription: still the Bifrost+cliproxy path.

		Goes through save_llm_pool (not _add_model_row) because only that path
		persists the encrypted ``subscription_accounts`` JSON the row needs.
		"""
		from unittest.mock import patch

		from jarvis import onboarding

		payload = [
			{
				"provider": "openai_compat",
				"model": "gpt-4o",
				"tier": "strong",
				"order": 0,
				"api_key": "sk-p1",
				"base_url": "https://api.openai.com",
			},
			{
				"model": "gpt-5.5",
				"tier": "cheap",
				"order": 1,
				"subscription": {
					"rotation": "sticky",
					"accounts": [
						{
							"upstream": "openai",
							"account_ref": "ACC_SUB_1",
							"label": "sub@example.com",
							"oauth_blob": '{"refresh_token":"fake-rt-secret"}',
						}
					],
				},
			},
		]
		with (
			patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}),
			patch("jarvis.admin_client.post_update_llm_creds"),
		):
			onboarding.save_llm_pool(frappe.as_json(payload), preset=None, routing_mode="failover")
		frappe.db.commit()

	def test_pool_mode_resolver_still_returns_empty_for_the_one_shot_callers(self):
		"""_resolve_model_and_provider's contract is UNCHANGED: "" means "no opinion".

		Two callers depend on that and must not be disturbed by the session-pin fix --
		the auto-title job (chat/title.py) and pattern-polish (learning/polish.py) run
		throwaway one-shot gateway turns and pass this straight through as an INLINE
		modelOverride, where "" correctly means "omit the field". Handing them a concrete
		"jarvis-pool" would push an explicit override down a path they never exercised,
		and both swallow their exceptions -- so a rejection would degrade silently into
		crude titles and unpolished patterns.
		"""
		from jarvis.chat.worker import _resolve_model_and_provider

		self._pool_of_two()
		for override in ("", "a-model-the-customer-deleted"):
			conv = self._make_conv(model_override=override)
			effective_model, provider = _resolve_model_and_provider(conv)
			self.assertEqual(
				effective_model,
				"",
				f"override={override!r} must resolve to '' (no opinion); got: {effective_model!r}",
			)
			self.assertIsNone(provider)

	def test_api_key_pool_is_not_proxy_active(self):
		"""A pool of two BYO api keys deploys NO sidecar, so proxy_active must be 0.

		jarvis-fleet-agent renders it agent-direct: each key becomes its own
		provider inside agent, which drives failover itself. Deriving
		proxy_active=1 here is the root of the dead "Auto" turn below.
		"""
		self._pool_of_two()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(int(settings.proxy_active or 0), 0)

	def test_subscription_pool_is_proxy_active(self):
		"""Any enabled subscription keeps the Bifrost+cliproxy sidecars."""
		self._pool_with_subscription()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(int(settings.proxy_active or 0), 1)

	def test_session_model_for_byo_pool_with_no_pin_resets_to_the_agent_default(self):
		"""An unpinned agent-direct pool RESETS the session; it does not name a model.

		agent remembers a session's model across turns, so "" ("send nothing") left a
		conversation that had ONCE been pinned pinned forever: selecting "Auto" wrote
		model_override="" and flipped the pill while agent went right on calling the old
		model. Clearing a pin has to be an explicit instruction. (jarvis#299)

		The instruction is None -> sessions.patch {"model": null}, which agent's
		isDefault branch answers by deleting the session's modelOverride and
		modelOverrideSource.

		It must NOT be the pool's primary model id, which is what this used to return. Any
		named model leaves the session model-OVERRIDDEN unless it resolves EXACTLY to the
		rendered agent default; on a mismatch agent stores modelOverrideSource:"user"
		and resolveEffectiveModelFallbacks then returns [], so the conversation runs with
		zero failover candidates. Render races, stale specs and legacy "jarvis-pool" pins
		make that mismatch real. (Marking the override modelOverrideSource:"auto" would
		satisfy that branch, but the field is not in the sessions.patch schema and the
		gateway rejects it with INVALID_REQUEST, so not overriding is the only route.)
		"""
		from jarvis.chat.worker import _session_model_for

		self._pool_of_two()
		conv = self._make_conv(model_override="")
		model, provider = _session_model_for(conv)
		self.assertIsNone(
			model,
			"must be None (reset the session). A model id -- the pool primary or the "
			"jarvis-pool placeholder -- overrides the session and zeroes failover; "
			'"" would skip the patch entirely and leave a stale pin live.',
		)
		self.assertIsNone(provider)

	def test_session_model_for_subscription_pool_with_no_pin_resets_to_the_agent_default(self):
		"""A pool that keeps the Bifrost + cliproxy sidecars RESETS the session too.

		It used to name the bare placeholder "jarvis-pool". On the 2026.11 agent runtime a bare id is
		attached to the first provider that could host it, and a pool that also holds API-key
		models renders those as their own providers ("anthropic-0", ...), so the placeholder
		became "anthropic-0/jarvis-pool" and the first message of every new chat failed with
		"Unknown model" while a model picked by hand worked. Resetting leaves the container's
		own default, which the fleet renders as the qualified pool route with the other legs
		as its fallbacks, so nothing names a model the container could misread.
		"""
		from jarvis.chat.turn_handler import _session_model_patch
		from jarvis.chat.worker import _session_model_for

		self._pool_with_subscription()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(int(settings.proxy_active or 0), 1)  # the sidecar shape, not agent-direct
		conv = self._make_conv(model_override="")
		model, provider = _session_model_for(conv)
		self.assertIsNone(model)
		self.assertIsNone(provider)
		self.assertEqual(_session_model_patch(conv), (True, None))  # sessions.patch {"model": null}

	def test_a_sidecar_pool_still_pins_the_model_a_customer_picked(self):
		"""Only the Auto case changed: a model picked by hand is still sent, so failover is
		still dropped for it on purpose. Break: resetting every turn of a sidecar pool."""
		from jarvis.chat.worker import _session_model_for

		self._pool_with_subscription()
		conv = self._make_conv(model_override="gpt-5.5")
		model, _provider = _session_model_for(conv)
		self.assertEqual(model, "gpt-5.5")

	def _pool_claude_and_chatgpt(self, claude_first):
		"""A Claude-plan leg (native claude-cli) beside a ChatGPT leg (Bifrost)."""
		from unittest.mock import patch

		from jarvis import onboarding

		claude = {
			"provider": "Anthropic",
			"model": "claude-opus-5",
			"tier": "strong",
			"order": 0 if claude_first else 1,
			"subscription": {
				"upstream": "anthropic",
				"accounts": [
					{
						"upstream": "anthropic",
						"account_ref": "CLAUDE_SESSION_1",
						"label": "Claude subscription",
						"oauth_blob": frappe.as_json(
							{
								"type": "oauth",
								"provider": "anthropic",
								"credential_kind": "claude_cli_login",
								"account_email": "claude@example.com",
							}
						),
					}
				],
			},
		}
		chatgpt = {
			"model": "gpt-5.6-terra",
			"tier": "cheap",
			"order": 1 if claude_first else 0,
			"subscription": {
				"rotation": "sticky",
				"accounts": [
					{
						"upstream": "openai",
						"account_ref": "ACC_SUB_2",
						"label": "sub@example.com",
						"oauth_blob": '{"refresh_token":"fake-rt-secret"}',
					}
				],
			},
		}
		with (
			patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}),
			patch("jarvis.admin_client.post_update_llm_creds"),
		):
			onboarding.save_llm_pool(frappe.as_json([claude, chatgpt]), preset=None, routing_mode="failover")
		frappe.db.commit()

	def test_session_model_for_pool_with_native_claude_leg_resets_in_both_orders(self):
		"""Claude + ChatGPT is NOT a Bifrost chain, so the session must be RESET, never
		pinned to "jarvis-pool".

		Fleet renders the Claude leg as the claude-cli runtime and the ChatGPT leg as
		the proxy route, and the agent owns the failover between them. A rule that
		pinned "jarvis-pool" whenever proxy_active is set (it is, for the ChatGPT
		sibling) did exactly that: with ChatGPT primary it happened to equal the rendered
		default, but with Claude primary the agent stored it as a USER override, every turn went to
		ChatGPT, and the fallback chain collapses to []. Seen live on 2026-09-19:
		"configured fallbacks disabled by user model override".
		"""
		from jarvis.chat.worker import _session_model_for

		for claude_first in (True, False):
			with self.subTest(claude_first=claude_first):
				self._pool_claude_and_chatgpt(claude_first)
				settings = frappe.get_single("Jarvis Settings")
				self.assertEqual(int(settings.proxy_active or 0), 1, "ChatGPT leg keeps the proxy")
				conv = self._make_conv(model_override="")
				model, provider = _session_model_for(conv)
				self.assertIsNone(model)
				self.assertIsNone(provider)

	def test_session_model_for_stale_pin_resets_to_the_agent_default(self):
		"""A pin naming a model the customer has since REMOVED from the pool resets the
		session rather than leaking a dead model id through to agent.

		The reset is None (walk back to the agent default), not the primary's id: a
		customer who deleted their pinned model has expressed no preference, so pinning
		them to something else on their behalf would disable failover for a choice they
		never made."""
		from jarvis.chat.worker import _session_model_for

		self._pool_of_two()
		conv = self._make_conv(model_override="a-model-the-customer-deleted")
		model, provider = _session_model_for(conv)
		self.assertIsNone(model)
		self.assertIsNone(provider)

	def test_session_model_for_single_model_tenant_is_unchanged(self):
		"""A one-model config is not a pool at all: the flat llm_model still wins."""
		from jarvis.chat.worker import _session_model_for

		self._save_pool(
			[
				{
					"provider": "openai_compat",
					"model": "gpt-4o",
					"tier": "strong",
					"order": 0,
					"api_key": "sk-solo",
				}
			]
		)
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(int(settings.proxy_active or 0), 0)
		model, _ = _session_model_for(self._make_conv(model_override=""))
		self.assertEqual(model, "gpt-4o")

	def test_session_model_for_honours_a_valid_pin(self):
		"""A GENUINE pin still pins, and must: agent deliberately disables failover
		for an explicit user pick, and the reset above must not quietly widen that."""
		from jarvis.chat.worker import _session_model_for

		self._pool_of_two()
		conv = self._make_conv(model_override="gpt-3.5-turbo")
		model, provider = _session_model_for(conv)
		self.assertEqual(model, "gpt-3.5-turbo")
		self.assertIsNone(provider)

	def test_session_model_patch_puts_the_byo_pool_reset_on_the_wire(self):
		"""End of the chain: an unpinned agent-direct pool must reach the transport as
		"patch, with a null model", not as "skip". _session_model_patch is where the
		three-way answer is folded, so a regression that turned the reset back into a skip
		would show up here even if _session_model_for still returned None."""
		from jarvis.chat.turn_handler import _session_model_patch

		self._pool_of_two()
		self.assertEqual(_session_model_patch(self._make_conv(model_override="")), (True, None))
		self.assertEqual(
			_session_model_patch(self._make_conv(model_override="gpt-3.5-turbo")), (True, "gpt-3.5-turbo")
		)

	def test_pool_mode_validates_override_against_enabled_models(self):
		"""Pool mode, model_override in enabled models → override returned."""
		from jarvis.chat.worker import _resolve_model_and_provider

		self._save_pool(
			[
				{
					"provider": "openai_compat",
					"model": "gpt-4o",
					"tier": "strong",
					"order": 0,
					"api_key": "sk-p1",
				},
				{
					"provider": "openai_compat",
					"model": "gpt-3.5-turbo",
					"tier": "cheap",
					"order": 1,
					"api_key": "sk-p2",
				},
			]
		)

		conv = self._make_conv(model_override="gpt-4o")
		effective_model, _ = _resolve_model_and_provider(conv)
		self.assertEqual(
			effective_model, "gpt-4o", f"Valid pool override must be accepted; got: {effective_model!r}"
		)

	def test_worker_catches_admin_validation_error(self):
		"""AdminValidationError from pool sync → last_sync_status contains 'validation'."""
		from unittest.mock import patch

		from jarvis.exceptions import AdminValidationError

		# Set up 2 models so proxy path is taken.
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			api_key="sk-av-key-1",
			base_url="https://api.openai.com",
		)
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-3.5-turbo",
			tier="cheap",
			order=1,
			api_key="sk-av-key-2",
			base_url="https://api.openai.com",
		)

		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			settings.save()

		err = AdminValidationError("pool model config rejected by admin")
		with patch("jarvis.admin_client.post_update_llm_pool", side_effect=err):
			_enqueued_sync_via_admin_pool()

		settings = frappe.get_single("Jarvis Settings")
		status = settings.last_sync_status or ""
		self.assertIn("validation", status.lower(), f"Expected 'validation' in status; got: {status!r}")

	def test_routing_mode_field_exists_in_settings_schema(self):
		"""Jarvis Settings must have routing_mode Select field."""
		meta = frappe.get_meta("Jarvis Settings")
		fields = {f.fieldname: f for f in meta.fields}
		self.assertIn("routing_mode", fields, "Jarvis Settings must have 'routing_mode' field")
		f = fields["routing_mode"]
		self.assertEqual(f.fieldtype, "Select", "routing_mode must be of type Select")


class TestSessionModelPatchFold(FrappeTestCase):
	"""_session_model_patch folds _session_model_for's three-way answer into
	(should_patch, model_ref). The fold lives in ONE place precisely because a call site
	that only tested truthiness would swallow the None (RESET) case and leave a stale pin
	live - that is jarvis#299 - so it is asserted here rather than at each call site.

	Driven off a stubbed _session_model_for so all four shapes are covered without four
	settings fixtures; the pool-awareness class above pins the real-settings end.
	"""

	def _fold(self, model, provider):
		from unittest.mock import patch

		from jarvis.chat import turn_handler

		with patch.object(turn_handler, "_session_model_for", return_value=(model, provider)):
			return turn_handler._session_model_patch(object())

	def test_empty_string_skips_the_patch(self):
		"""Direct mode with no model configured at all: nothing useful to say."""
		self.assertEqual(self._fold("", None), (False, None))

	def test_none_is_patched_as_an_explicit_reset(self):
		"""None must PATCH, carrying a null ref. Skipping here would leave a stale pin."""
		self.assertEqual(self._fold(None, None), (True, None))

	def test_bare_model_goes_through_verbatim(self):
		self.assertEqual(self._fold("gpt-4o", None), (True, "gpt-4o"))

	def test_oauth_provider_qualifies_the_ref(self):
		self.assertEqual(self._fold("gpt-5.5", "openai"), (True, "openai/gpt-5.5"))


# ---------------------------------------------------------------------------
# FT4b: Real DB-backed validate_models tests (never-raises contract)
# ---------------------------------------------------------------------------


class TestFT4bValidateModelsNeverRaises(_RT3SettingsTestCase):
	"""FT4b: Real-DB and mock-decrypt tests verifying the 'never raises' contract
	of validate_models when reading oauth_blob / api_key via get_password.
	"""

	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		frappe.db.commit()

	def test_real_db_backed_subscription_resave_does_not_produce_malformed_error(self):
		"""FT4b DB-backed path: save a Jarvis Settings with a real subscription model +
		account whose oauth_blob is encrypted in the DB.  Re-loading the doc and
		running validate_models on the reloaded doc must NOT produce a 'malformed'
		error and must NOT raise.

		This exercises the real DB + get_password path (not the frappe._dict fallback
		used by test_resave_db_backed_subscription_tenant_does_not_raise_malformed_blob).
		"""
		from unittest.mock import patch

		# Step 1: build and save settings with a subscription model + account.
		settings = frappe.get_single("Jarvis Settings")

		# Subscription model with one account whose oauth_blob will be encrypted.
		sub_row = frappe.new_doc("Jarvis LLM Pool Model")
		sub_row.model = "gpt-5.5-db-backed"
		sub_row.tier = "cheap"
		sub_row.order = 99
		sub_row.enabled = 1
		sub_row.credential_type = "subscription"

		acc_row = frappe.new_doc("Jarvis LLM Pool Subscription Account")
		acc_row.upstream = "openai"
		acc_row.account_ref = "ACC_DB_BACKED_FT4B_001"
		acc_row.label = "db-backed-ft4b@example.com"
		acc_row.oauth_blob = '{"token": "real_token", "refresh": "real_refresh"}'
		sub_row.append("accounts", acc_row)

		settings.append("models", sub_row)

		# A second strong api_key model so proxy_active triggers (≥2 models).
		strong_row = frappe.new_doc("Jarvis LLM Pool Model")
		strong_row.model = "gpt-4o-db-backed"
		strong_row.tier = "strong"
		strong_row.order = 98
		strong_row.enabled = 1
		strong_row.credential_type = "api_key"
		strong_row.api_key = "sk-db-backed-ft4b-key"
		strong_row.provider = "openai_compat"
		strong_row.base_url = "https://api.openai.com"
		settings.append("models", strong_row)

		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			settings.save()

		frappe.db.commit()

		# Step 2: reload from DB — oauth_blob will be masked "****" in-memory
		# but readable via row.get_password("oauth_blob") from __Auth table.
		from jarvis.jarvis.pool_serialize import validate_models

		reloaded = frappe.get_single("Jarvis Settings")

		try:
			errors = validate_models(reloaded)
		except Exception as exc:
			self.fail(f"validate_models raised on reloaded DB-backed doc: {exc}")

		malformed_errors = [e for e in errors if "malformed" in e.lower()]
		self.assertEqual(
			malformed_errors,
			[],
			f"Re-running validate_models on a reloaded DB-backed subscription doc must NOT "
			f"report 'malformed'; got errors: {errors}",
		)

	def test_validate_models_decrypt_error_returns_clean_error_string_not_raise(self):
		"""FT4b decrypt-error path: if get_password raises for oauth_blob on a DB-backed
		account row, validate_models must return a clean error string containing
		'cannot read' or 'decryption error' and must NOT propagate the exception.

		Mocks get_password to raise so the test is independent of real key material.
		"""
		from unittest.mock import MagicMock

		from jarvis.jarvis.pool_serialize import validate_models

		# Build an account object that looks like a real child-doc row
		# (has get_password callable) but whose get_password always raises.
		acc = MagicMock()
		acc.get_password = MagicMock(side_effect=Exception("simulated decryption failure"))
		# Non-empty field so _get_password knows the field is set and re-raises.
		acc.oauth_blob = "***masked***"
		acc.get = MagicMock(return_value="***masked***")
		acc.account_ref = "ACC_DECRYPT_ERR_FT4B"
		acc.upstream = "openai"
		acc.label = "decrypt-err@example.com"

		m = _subscription_model(accounts=[acc])
		settings = _make_settings_with_models([m])

		# validate_models must NOT raise.
		try:
			errors = validate_models(settings)
		except Exception as exc:
			self.fail(f"validate_models must never raise; got exception on decrypt error: {exc}")

		# Must return a clean, human-readable error string about the failure.
		self.assertTrue(
			any("decryption error" in e.lower() or "cannot read" in e.lower() for e in errors),
			f"Expected a clean 'decryption error' / 'cannot read' error string; got: {errors}",
		)


# ---------------------------------------------------------------------------
# JARVIS-2026-07-08 onboarding-audit fixes: durable sync status + honest
# pool readiness. (Faults (a)/(c) of the incident + the state-mismatch gate.)
# ---------------------------------------------------------------------------

from unittest.mock import patch

from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import _PENDING_APPLYING_STATUS


class TestOnboardingAuditFixes(_RT3SettingsTestCase):
	"""Pins the incident-class behaviors:

	1. A NON-Admin* exception in the pool sync worker (rq JobTimeoutException,
	   programmer error, ...) leaves a terminal 'failed:' status that SURVIVES
	   the frappe.db.rollback() Frappe's execute_job performs on any job
	   exception - previously the finally-backstop write was uncommitted and
	   rolled back with it, pinning the UI poller on 'pending:' forever.
	2. A successful pool sync stamps llm_pool_synced_at.
	3. is_ready_for_chat treats proxy_active as intent, not provisioning
	   success: a never-applied pool is NOT ready (reason
	   llm_pool_provisioning); an ever-applied pool stays ready through a
	   later re-save's transient pending/failed.
	4. The sync jobs' RQ envelopes (300s) exceed the admin HTTP budgets they
	   wrap (120s pool / 90s single-model + lock waits + retries).
	5. The provisioning exits confirm an unrecorded apply with admin before
	   declaring the workspace not chat-ready (#576), and damp the probe.
	"""

	def setUp(self):
		super().setUp()
		# _confirm_apply_via_admin caches a MISS for 10s, and this whole class runs
		# well inside that window. A leftover entry would suppress the probe the
		# next case is trying to exercise, so a real regression could pass.
		from jarvis.account import _APPLY_CONFIRM_MISS_KEY

		frappe.cache().delete_value(_APPLY_CONFIRM_MISS_KEY)
		# Sibling cases here db_set the Single directly; without this a later read
		# can be served a stale cached doc and the gate judges the wrong state.
		frappe.clear_document_cache("Jarvis Settings", "Jarvis Settings")

	def _seed_pool(self):
		"""Two api_key models -> proxy_active=1, sync job enqueued (mocked ok)."""
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			api_key="sk-audit-key-1",
			base_url="https://api.openai.com",
		)
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-3.5-turbo",
			tier="cheap",
			order=1,
			api_key="sk-audit-key-2",
			base_url="https://api.openai.com",
		)
		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			settings.save()

	@staticmethod
	def _as_background_job():
		"""Simulate execute_job's worker context: _commit_terminal_sync_status
		commits ONLY when frappe.local.job is set (the real-worker signal), so
		durability tests must fake it - and everything else in the suite runs
		WITHOUT it, preserving FrappeTestCase transaction isolation."""
		from contextlib import contextmanager

		@contextmanager
		def _ctx():
			had_job, prior = hasattr(frappe.local, "job"), getattr(frappe.local, "job", None)
			frappe.local.job = frappe._dict(method="test")
			try:
				yield
			finally:
				if had_job:
					frappe.local.job = prior
				else:
					del frappe.local.job  # a leftover None still reads as "in a job" to frappe

		return _ctx()

	def test_unexpected_pool_sync_error_status_survives_rollback(self):
		"""RuntimeError (stand-in for rq JobTimeoutException - both take the
		non-Admin* path) -> finally writes 'failed: unexpected error' AND
		commits it, so execute_job's rollback can't undo it."""
		self._seed_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("last_sync_status", "pending: provisioning container (pool)", update_modified=False)
		frappe.db.commit()

		with (
			patch(
				"jarvis.jarvis.doctype.jarvis_settings.jarvis_settings._post_pool_with_retry",
				side_effect=RuntimeError("job timeout simulation"),
			),
			self._as_background_job(),
		):
			with self.assertRaises(RuntimeError):
				_enqueued_sync_via_admin_pool()

		# Simulate Frappe's execute_job exception handler.
		frappe.db.rollback()

		status = frappe.db.get_single_value("Jarvis Settings", "last_sync_status") or ""
		self.assertTrue(
			status.startswith("failed: unexpected error"),
			"the terminal failure status must survive the job-runner rollback "
			f"(was the finally-backstop committed?); got: {status!r}",
		)

	def test_pool_sync_ok_stamps_llm_pool_synced_at(self):
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_pool_synced_at", None, update_modified=False)
		frappe.db.commit()

		self._seed_pool()
		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			_enqueued_sync_via_admin_pool()

		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(settings.llm_pool_synced_at, "a successful pool apply must stamp llm_pool_synced_at")
		self.assertTrue(
			(settings.last_sync_status or "").startswith("ok"),
			f"expected ok status, got: {settings.last_sync_status!r}",
		)

	def test_pending_applying_flips_to_ok_when_admin_reports_ready(self):
		"""Round-4 review R4-P0-6: a pending-applying sync converges once admin's
		read-only serving verdict (get_connection -> chat_readiness) reports Ready.
		The poller flips the durable marker + status to ok, and stays pending while
		admin is not Ready."""
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			_PENDING_APPLYING_STATUS,
		)
		from jarvis.onboarding import get_llm_sync_status

		# Pool mode is DERIVED from models[], so seed real rows: a forced flag on an
		# empty pool is not a pool tenant, and the marker this asserts on
		# (llm_pool_synced_at vs llm_direct_synced_at) is chosen by that derivation.
		self._seed_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set(
			{
				"llm_pool_synced_at": None,
				"last_sync_status": _PENDING_APPLYING_STATUS,
			},
			update_modified=False,
		)
		frappe.db.commit()
		# Admin not yet Ready -> stays pending, no marker.
		with patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Configuring"}):
			out = get_llm_sync_status()
		self.assertTrue(out["last_sync_status"].startswith("pending"))
		self.assertIsNone(frappe.get_single("Jarvis Settings").llm_pool_synced_at)
		# Admin now Ready -> flip to ok + stamp the durable marker.
		with patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}):
			out = get_llm_sync_status()
		self.assertTrue(
			out["last_sync_status"].startswith("ok"),
			f"expected ok after admin Ready, got: {out['last_sync_status']!r}",
		)
		self.assertTrue(frappe.get_single("Jarvis Settings").llm_pool_synced_at)

	def test_pending_applying_stays_pending_when_admin_unreachable(self):
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			_PENDING_APPLYING_STATUS,
		)
		from jarvis.onboarding import get_llm_sync_status

		settings = frappe.get_single("Jarvis Settings")
		settings.db_set(
			{
				"proxy_active": 1,
				"llm_pool_synced_at": None,
				"last_sync_status": _PENDING_APPLYING_STATUS,
			},
			update_modified=False,
		)
		frappe.db.commit()
		with patch("jarvis.admin_client.get_connection", side_effect=RuntimeError("admin down")):
			out = get_llm_sync_status()
		self.assertTrue(
			out["last_sync_status"].startswith("pending"),
			"an admin error must leave the status pending, never crash the poller",
		)

	def test_pool_sync_blocked_is_failed_no_stamp(self):
		"""status="blocked" (subscription pool with no OAuth blobs) is terminal
		failed — never a first-success."""
		self._seed_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_pool_synced_at", None, update_modified=False)
		frappe.db.commit()
		with patch(
			"jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool", "status": "blocked"}
		):
			_enqueued_sync_via_admin_pool()
		settings = frappe.get_single("Jarvis Settings")
		self.assertIsNone(settings.llm_pool_synced_at)
		self.assertTrue(
			(settings.last_sync_status or "").startswith("failed"),
			f"expected failed, got: {settings.last_sync_status!r}",
		)

	# -- is_ready_for_chat gate ------------------------------------------

	def _set_pool_gate_state(self, *, synced_at, status):
		# Pool mode is DERIVED from models[], so the gate needs real rows: forcing
		# proxy_active on an empty pool no longer reads as a pool tenant, and a BYO
		# api-key pool's proxy_active is 0 by design (agent-direct, no sidecar).
		settings = frappe.get_single("Jarvis Settings")
		if len([m for m in (settings.models or []) if m.enabled]) < 2:
			self._seed_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_pool_synced_at", synced_at, update_modified=False)
		settings.db_set("last_sync_status", status, update_modified=False)
		frappe.db.commit()

	def test_never_applied_pool_pending_is_not_ready(self):
		from jarvis.account import is_ready_for_chat

		self._set_pool_gate_state(synced_at=None, status="pending: provisioning container (pool)")
		result = is_ready_for_chat()
		self.assertFalse(result.get("ready"), f"a never-applied pool must not be chat-ready; got: {result}")
		self.assertEqual(result.get("reason"), "llm_pool_provisioning")

	def test_never_applied_pool_failed_is_not_ready(self):
		from jarvis.account import is_ready_for_chat

		self._set_pool_gate_state(synced_at=None, status="failed: unexpected error; see Error Log")
		result = is_ready_for_chat()
		self.assertFalse(result.get("ready"))
		self.assertEqual(result.get("reason"), "llm_pool_provisioning")

	def test_ever_applied_pool_stays_ready_through_resave_pending(self):
		"""An ESTABLISHED tenant whose pool applied once keeps chatting on the
		container's previous config while a re-save is mid-sync AND the control
		plane is briefly unreachable - it must NOT be bounced to onboarding over a
		transient pending/failed. Establishedness is the explicit chat_was_ready_at
		proof; the admin outage is what makes this the fail-open cohort test."""
		from unittest.mock import patch

		from jarvis import account
		from jarvis.account import is_ready_for_chat

		frappe.db.set_value(
			"Jarvis Settings",
			"Jarvis Settings",
			"chat_was_ready_at",
			"2026-01-01 00:00:00",
			update_modified=False,
		)
		# Presence-rule established proof: clear any anchor a sibling test earned so
		# the fence does not reject this artificially-seeded marker (the fence has
		# dedicated coverage in test_account).
		frappe.db.set_value(
			"Jarvis Settings", "Jarvis Settings", "chat_ready_authority", "", update_modified=False
		)
		with patch("jarvis.admin_client.get_connection", side_effect=Exception("admin outage")):
			self._set_pool_gate_state(
				synced_at=frappe.utils.now(), status="pending: provisioning container (pool)"
			)
			account._bust_chat_gate()
			self.assertTrue(is_ready_for_chat().get("ready"))
			self._set_pool_gate_state(
				synced_at=frappe.utils.now(), status="failed: rate-limited; retry_after=90s"
			)
			account._bust_chat_gate()
			self.assertTrue(is_ready_for_chat().get("ready"))
		account._bust_chat_gate()

	def test_legacy_ok_status_alone_does_not_open_the_gate(self):
		"""last_sync_status is SHARED with the single-model sync: a stale
		'ok (reload via admin)' from a queued legacy creds job must not make
		a never-applied pool look ready. Only the marker counts."""
		from jarvis.account import is_ready_for_chat

		self._set_pool_gate_state(synced_at=None, status="ok (reload via admin)")
		result = is_ready_for_chat()
		self.assertFalse(result.get("ready"))
		self.assertEqual(result.get("reason"), "llm_pool_provisioning")

	# -- jarvis #576: the gate confirms an unrecorded apply with admin ----
	#
	# The provisioning exits are what render "Chat may not work yet"; they used
	# to return that verdict without ever asking the control plane, so an apply
	# that converged after the sync job's in-band poll gave up left the customer
	# staring at the banner while the container served turns, until the */5
	# reconcile happened to tick. These pin the confirm-on-read behaviour AND
	# its damping.

	_READINESS_PROBE = "jarvis.jarvis.doctype.jarvis_settings.jarvis_settings._admin_chat_readiness"

	def test_unproven_pool_goes_ready_when_admin_confirms(self):
		"""admin reporting Ready IS the confirmation the marker wants (it gates
		Ready on applied_version >= desired_version), so the gate must accept it
		rather than wait for the scheduled reconcile to notice the same fact."""
		from jarvis.account import is_ready_for_chat

		self._set_pool_gate_state(synced_at=None, status=_PENDING_APPLYING_STATUS)
		# _confirm_apply_via_admin stamps the marker via the mocked probe, then
		# is_ready_for_chat proceeds to _admin_chat_gate, which asks admin AGAIN via
		# get_connection. Present the same Ready consistently, or the gate's
		# unestablished fail-closed (no chat_was_ready_at yet) decides instead of the
		# confirmation under test. Same idiom as
		# test_a_confirmation_is_not_damped_by_an_earlier_miss.
		from jarvis import account

		account._bust_chat_gate()
		with (
			patch(self._READINESS_PROBE, return_value=("Ready", "")),
			patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}),
		):
			result = is_ready_for_chat()
		account._bust_chat_gate()
		self.assertTrue(result.get("ready"), f"admin confirmed the apply; got: {result}")

		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(
			settings.llm_pool_synced_at,
			"the confirmation must stamp the durable marker, or every load re-probes",
		)
		# The second face of #576: Settings reads "Applying to your agent" off
		# last_sync_status, so a confirmation that only moved the gate would
		# leave the pane still claiming an apply is in flight.
		self.assertTrue(
			(settings.last_sync_status or "").startswith("ok"),
			f"a converged apply must clear the pending status; got: {settings.last_sync_status!r}",
		)

	def test_unproven_pool_stays_provisioning_when_admin_says_not_ready(self):
		"""Fails CLOSED. Admin answering with a non-Ready state is a real
		verdict, not a confirmation - the banner is correct there."""
		from jarvis.account import is_ready_for_chat

		self._set_pool_gate_state(synced_at=None, status=_PENDING_APPLYING_STATUS)
		with patch(self._READINESS_PROBE, return_value=("Provisioning", "container starting")):
			result = is_ready_for_chat()
		self.assertFalse(result.get("ready"))
		self.assertEqual(result.get("reason"), "llm_pool_provisioning")
		self.assertFalse(
			frappe.get_single("Jarvis Settings").llm_pool_synced_at,
			"a non-Ready verdict must never stamp the evidence marker",
		)

	def test_unproven_pool_stays_provisioning_when_admin_is_unreachable(self):
		"""_admin_chat_readiness returns (None, err) rather than raising; the
		gate must treat "no answer" as "no confirmation" and never 500."""
		from jarvis.account import is_ready_for_chat

		self._set_pool_gate_state(synced_at=None, status="failed: admin unreachable: timeout")
		with patch(self._READINESS_PROBE, return_value=(None, "timeout")):
			result = is_ready_for_chat()
		self.assertFalse(result.get("ready"))
		self.assertEqual(result.get("reason"), "llm_pool_provisioning")
		self.assertFalse(frappe.get_single("Jarvis Settings").llm_pool_synced_at)

	def test_a_miss_is_damped_so_the_wizard_poll_cannot_hammer_admin(self):
		"""OnboardingView polls readiness 30 times at 2.5s after a Connect. Without
		damping each tick would be an admin round-trip; this pins that a miss is
		cached, so removing the cache turns this test red rather than turning
		production into a 30x amplifier."""
		from jarvis.account import is_ready_for_chat

		self._set_pool_gate_state(synced_at=None, status=_PENDING_APPLYING_STATUS)
		with patch(self._READINESS_PROBE, return_value=("Provisioning", "")) as probe:
			is_ready_for_chat()
			is_ready_for_chat()
			is_ready_for_chat()
		self.assertEqual(probe.call_count, 1, "a cached miss must suppress the follow-up probes")

	def test_a_confirmation_is_not_damped_by_an_earlier_miss(self):
		"""The damping is a rate limit on asking, not a lock on the answer: once
		the cached miss expires the very next probe must be able to confirm.
		Pinned by clearing the key, which is what its TTL does in production."""
		from jarvis.account import _APPLY_CONFIRM_MISS_KEY, is_ready_for_chat

		self._set_pool_gate_state(synced_at=None, status=_PENDING_APPLYING_STATUS)
		with patch(self._READINESS_PROBE, return_value=("Provisioning", "")):
			self.assertFalse(is_ready_for_chat().get("ready"))
		frappe.cache().delete_value(_APPLY_CONFIRM_MISS_KEY)
		# The confirm probe is not the only admin call on the ready path: once
		# _confirm_apply_via_admin stamps the marker, is_ready_for_chat proceeds to the
		# final _admin_chat_gate, which asks admin again. In production that is the same
		# control plane that just answered Ready, so present it consistently - otherwise
		# the gate's unestablished-workspace fail-closed (a workspace with no
		# chat_was_ready_at marker gets readiness_unconfirmed on an admin outage), not the
		# damping under test, is what decides. Bust the gate cache so the fresh verdict is
		# computed rather than a stale one (the idiom in the grandfather test above).
		from jarvis import account

		account._bust_chat_gate()
		with (
			patch(self._READINESS_PROBE, return_value=("Ready", "")),
			patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}),
		):
			self.assertTrue(is_ready_for_chat().get("ready"))
		account._bust_chat_gate()

	def test_unproven_direct_tenant_goes_ready_when_admin_confirms(self):
		"""The single-model leg strands the same way and is rescued by the same
		reconcile, so it must be confirmable from the gate too - the marker it
		stamps is llm_direct_synced_at, not the pool one."""
		from jarvis.account import is_ready_for_chat

		self._clear_models()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set(
			{
				"llm_pool_synced_at": None,
				"llm_direct_synced_at": None,
				"llm_auth_mode": "api_key",
				"llm_provider": "openai",
				"llm_model": "gpt-4o-mini",
				"proxy_active": 0,
				"preset": "",
				"last_sync_status": _PENDING_APPLYING_STATUS,
			},
			update_modified=False,
		)
		# db_set, not the password store, and deliberately NOT committed. db_set on
		# a Password field writes the plaintext column and never touches __Auth
		# (jarvis/_password_utils.py), and get_password prefers that column, so this
		# is all the gate reads. It also leaves no __Auth row to outlive the rollback
		# that makes these tests safe to run against a real site - the exact hazard
		# filed as #566.
		settings.db_set("llm_api_key", "sk-test-direct", update_modified=False)
		frappe.clear_document_cache("Jarvis Settings", "Jarvis Settings")

		# Same two-call shape as the pool case: the confirm probe stamps the marker,
		# then _admin_chat_gate asks admin again via get_connection. Mock both so the
		# unestablished fail-closed does not stand in for the confirmation under test.
		from jarvis import account

		account._bust_chat_gate()
		with (
			patch(self._READINESS_PROBE, return_value=("Ready", "")),
			patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}),
		):
			result = is_ready_for_chat()
		account._bust_chat_gate()
		self.assertTrue(result.get("ready"), f"admin confirmed the direct apply; got: {result}")
		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(settings.llm_direct_synced_at, "the direct leg's own marker must be stamped")
		self.assertFalse(
			settings.llm_pool_synced_at,
			"a direct tenant must not be stamped as a pool tenant",
		)

	def test_backfill_patch_grandfathers_pre_marker_tenants(self):
		"""Tenants provisioned before llm_pool_synced_at existed are
		grandfathered by patch v1_10 (marker backfilled from last_sync_at
		when the pool demonstrably applied), NOT by a status heuristic in
		the gate."""
		from unittest.mock import patch

		from jarvis import account
		from jarvis.account import is_ready_for_chat
		from jarvis.patches.v1_10_backfill_llm_pool_synced_at import execute

		self._set_pool_gate_state(synced_at=None, status="ok (pool_update via admin)")
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("last_sync_at", frappe.utils.now(), update_modified=False)
		settings.db_set("chat_was_ready_at", None, update_modified=False)
		# v1_10 grandfathers PRE-CHANGE tenants, so reproduce the flag the OLD
		# "any 2+-model pool is proxied" rule persisted. The patch reads the
		# stored field on purpose - at migrate time on_update has not re-derived it.
		settings.db_set("proxy_active", 1, update_modified=False)
		frappe.db.commit()

		execute()

		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(settings.llm_pool_synced_at, "patch must backfill the marker for an applied pool")
		# v1_10 backfills the POOL marker, not the chat-ready one, so this is still a
		# workspace with no established history: the final managed gate asks admin.
		account._bust_chat_gate()
		with patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}):
			self.assertTrue(is_ready_for_chat().get("ready"))
		account._bust_chat_gate()

	def test_backfill_patch_stamps_even_non_ok_pool_tenants(self):
		"""Grandfathering is unconditional for pre-marker pool tenants: an
		established tenant whose LATEST re-save is transiently pending/failed
		at migrate time (container still serving the applied pool) was
		chat-ready before the deploy and must stay so after it."""
		from jarvis.patches.v1_10_backfill_llm_pool_synced_at import execute

		self._set_pool_gate_state(synced_at=None, status="failed: admin unreachable: transient")
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("last_sync_at", frappe.utils.now(), update_modified=False)
		# v1_10 grandfathers PRE-CHANGE tenants, so reproduce the flag the OLD
		# "any 2+-model pool is proxied" rule persisted. The patch reads the
		# stored field on purpose - at migrate time on_update has not re-derived it.
		settings.db_set("proxy_active", 1, update_modified=False)
		frappe.db.commit()
		execute()
		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(
			settings.llm_pool_synced_at, "pre-marker pool tenants must be grandfathered unconditionally"
		)

	def test_backfill_patch_skips_never_synced_pools(self):
		"""A pre-marker pool tenant whose sync NEVER completed (last_sync_at
		empty) has a demonstrably never-applied pool - stamping would
		permanently disarm the llm_pool_provisioning gate for a tenant whose
		chat has never worked."""
		from jarvis.patches.v1_10_backfill_llm_pool_synced_at import execute

		self._set_pool_gate_state(synced_at=None, status="failed: admin unreachable: since creation")
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("last_sync_at", None, update_modified=False)
		frappe.db.commit()
		execute()
		settings = frappe.get_single("Jarvis Settings")
		self.assertFalse(settings.llm_pool_synced_at, "never-synced pools must not be grandfathered")

	def test_backfill_patch_skips_non_pool_tenants(self):
		from jarvis.patches.v1_10_backfill_llm_pool_synced_at import execute

		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("llm_pool_synced_at", None, update_modified=False)
		frappe.db.commit()
		execute()
		settings = frappe.get_single("Jarvis Settings")
		self.assertFalse(settings.llm_pool_synced_at, "direct tenants must not be stamped")

	def test_direct_backfill_grandfathers_serving_direct_tenants(self):
		"""Round-4 review R4-P0-6: a pre-marker DIRECT api-key tenant with local
		creds that has EVER synced is grandfathered (llm_direct_synced_at
		backfilled from last_sync_at) so the new gate doesn't bounce it to
		onboarding mid-upgrade; a never-synced one is not stamped."""
		from jarvis.patches.v2_00_backfill_llm_direct_synced_at import execute

		settings = frappe.get_single("Jarvis Settings")
		settings.db_set(
			{
				"proxy_active": 0,
				"llm_auth_mode": "api_key",
				"llm_provider": "openai_compat",
				"llm_model": "gpt-4o",
				"llm_direct_synced_at": None,
				"last_sync_at": frappe.utils.now(),
			},
			update_modified=False,
		)
		settings.db_set("llm_api_key", "sk-grandfathered")
		frappe.db.commit()
		execute()
		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(
			settings.llm_direct_synced_at, "a serving pre-marker direct tenant must be grandfathered"
		)

	def test_direct_backfill_skips_never_synced(self):
		from jarvis.patches.v2_00_backfill_llm_direct_synced_at import execute

		settings = frappe.get_single("Jarvis Settings")
		settings.db_set(
			{
				"proxy_active": 0,
				"llm_auth_mode": "api_key",
				"llm_provider": "openai_compat",
				"llm_model": "gpt-4o",
				"llm_direct_synced_at": None,
				"last_sync_at": None,
			},
			update_modified=False,
		)
		settings.db_set("llm_api_key", "sk-never-synced")
		frappe.db.commit()
		execute()
		settings = frappe.get_single("Jarvis Settings")
		self.assertFalse(
			settings.llm_direct_synced_at, "a never-synced direct tenant must not be grandfathered"
		)

	def test_direct_backfill_skips_pool_tenants(self):
		from jarvis.patches.v2_00_backfill_llm_direct_synced_at import execute

		settings = frappe.get_single("Jarvis Settings")
		settings.db_set({"proxy_active": 1, "llm_direct_synced_at": None}, update_modified=False)
		frappe.db.commit()
		execute()
		settings = frappe.get_single("Jarvis Settings")
		self.assertFalse(
			settings.llm_direct_synced_at, "pool tenants gate on llm_pool_synced_at, not this marker"
		)

	def test_pool_sync_ok_status_survives_rollback(self):
		"""The OK terminal write (status + marker) must be committed too: an
		rq SIGALRM can fire AFTER the ok db_set but before job end, and the
		job-runner rollback would otherwise revert a SUCCESSFUL apply back
		to 'pending:' forever."""
		self._seed_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("last_sync_status", "pending: provisioning container (pool)", update_modified=False)
		settings.db_set("llm_pool_synced_at", None, update_modified=False)
		frappe.db.commit()

		with (
			patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}),
			self._as_background_job(),
		):
			_enqueued_sync_via_admin_pool()
		frappe.db.rollback()

		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(
			(settings.last_sync_status or "").startswith("ok"),
			f"ok status must survive rollback; got {settings.last_sync_status!r}",
		)
		self.assertTrue(settings.llm_pool_synced_at, "llm_pool_synced_at must survive rollback")

	def test_lock_loss_schedules_one_retry_then_terminal(self):
		"""Losing the sync lock must not strand a fresh tenant on a terminal
		'failed: skipped' - first loss re-enqueues one retry under its own
		job_id; only the retry's loss is terminal."""
		from contextlib import contextmanager

		@contextmanager
		def _never_acquired(*_a, **_kw):
			yield False

		captured = []
		with (
			patch("jarvis._redis_lock.redis_lock", _never_acquired),
			patch("frappe.enqueue", side_effect=lambda *a, **kw: captured.append(kw)),
		):
			_enqueued_sync_via_admin_pool(retry_left=1)
		status = frappe.db.get_single_value("Jarvis Settings", "last_sync_status") or ""
		self.assertTrue(
			status.startswith("pending: waiting for a concurrent sync"),
			f"first lock loss must stay pending-with-retry; got {status!r}",
		)
		self.assertEqual(len(captured), 1, "exactly one retry must be enqueued")
		# Per-level prefix + per-chain random suffix (two overlapping chains
		# at the same level must not dedup-collide and drop one).
		self.assertTrue(
			(captured[0].get("job_id") or "").startswith("jarvis_settings_sync:pool:retry:0:"),
			f"unexpected retry job_id: {captured[0].get('job_id')!r}",
		)
		self.assertEqual(captured[0].get("retry_left"), 0)

		captured.clear()
		with (
			patch("jarvis._redis_lock.redis_lock", _never_acquired),
			patch("frappe.enqueue", side_effect=lambda *a, **kw: captured.append(kw)),
		):
			_enqueued_sync_via_admin_pool(retry_left=0)
		status = frappe.db.get_single_value("Jarvis Settings", "last_sync_status") or ""
		self.assertTrue(
			status.startswith("failed: skipped"), f"retry exhaustion must be terminal; got {status!r}"
		)
		self.assertFalse(captured, "no further retries after exhaustion")

	# -- RQ envelope budgets ----------------------------------------------

	def test_sync_enqueues_share_the_budget_constant(self):
		"""BOTH sync enqueues (pool + single-model) must use
		ADMIN_SYNC_RQ_TIMEOUT_S - and the constant itself must clear the
		worst-case work it wraps (~430s: 60s lock wait + 3x120s pool POST
		attempts + sleeps). Tuning either enqueue away from the shared
		budget re-arms the JARVIS-2026-07-08 stuck-pending trigger."""
		from unittest.mock import patch as _patch

		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			ADMIN_SYNC_LOCK_RETRIES,
			ADMIN_SYNC_LOCK_TIMEOUT_S,
			ADMIN_SYNC_PRIMARY_LOCK_WAIT_S,
			ADMIN_SYNC_RETRY_LOCK_WAIT_S,
			ADMIN_SYNC_RQ_TIMEOUT_S,
		)

		self.assertGreaterEqual(
			ADMIN_SYNC_RQ_TIMEOUT_S, 440, "RQ envelope must exceed worst-case sync work (~430s)"
		)
		self.assertGreaterEqual(
			ADMIN_SYNC_LOCK_TIMEOUT_S,
			ADMIN_SYNC_RQ_TIMEOUT_S,
			"lock TTL must cover a holder running to its SIGALRM",
		)
		# A dead (SIGKILLed) holder blocks for the full TTL; the retry chain's
		# cumulative wait must outlive it or a fresh tenant's first sync can
		# exhaust every attempt against a corpse.
		cumulative_wait = (
			ADMIN_SYNC_PRIMARY_LOCK_WAIT_S + ADMIN_SYNC_LOCK_RETRIES * ADMIN_SYNC_RETRY_LOCK_WAIT_S
		)
		self.assertGreater(
			cumulative_wait,
			ADMIN_SYNC_LOCK_TIMEOUT_S,
			"retry-chain cumulative lock wait must outlive a dead holder's TTL",
		)
		# And the per-attempt wait must not eat the work budget: wait + POST
		# work (~425s: 2x150 pool attempts + 5s sleep + ~120s in-job convergence
		# poll, lock wait excluded) must fit the envelope. Tuning _POOL_SYNC_RETRIES,
		# the pool HTTP timeout, or _POOL_CONVERGE_DEADLINE_S moves this figure.
		self.assertLessEqual(
			ADMIN_SYNC_RETRY_LOCK_WAIT_S + 425,
			ADMIN_SYNC_RQ_TIMEOUT_S,
			"retry lock wait + worst-case POST+convergence work must fit the RQ envelope",
		)

		settings = frappe.get_single("Jarvis Settings")
		captured = []

		def _capture_enqueue(*args, **kwargs):
			captured.append(kwargs)

		with patch("frappe.enqueue", side_effect=_capture_enqueue):
			settings.db_set("last_sync_status", "", update_modified=False)
			settings._enqueue_pool_sync()
			with _patch.object(type(settings), "_classify_llm_change", return_value="restart"):
				settings._on_update_single_model_legacy()
		self.assertEqual(len(captured), 2)
		for kw in captured:
			self.assertEqual(kw.get("timeout"), ADMIN_SYNC_RQ_TIMEOUT_S)

	# -- Apply-warning propagation (subscription_status + warnings) -------
	#
	# The fleet-agent's PUT /v1/containers/{name}/llm-pool response carries
	# subscription_status + warnings alongside action/result. Persisted into
	# last_subscription_status / last_sync_warnings so the SPA (via
	# onboarding.get_llm_sync_status) can surface a subscription that loaded
	# but failed an upstream probe, instead of showing a blanket "ok".

	def test_pool_sync_persists_subscription_status_and_warnings(self):
		"""A successful apply that reports subscription_status/warnings must
		persist both, and last_sync_status must still start with the
		literal "ok" - _pool_sync_is_redundant()'s dedup gate depends on
		that exact prefix, so warnings must never be encoded into it."""
		self._seed_pool()
		warnings = [
			{
				"code": "subscription_unverified",
				"message": "cliproxy loaded the credential but the upstream rejected a 1-token probe",
			}
		]
		with patch(
			"jarvis.admin_client.post_update_llm_pool",
			return_value={"action": "pool_update", "subscription_status": "unverified", "warnings": warnings},
		):
			_enqueued_sync_via_admin_pool()

		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(settings.last_subscription_status, "unverified")
		self.assertEqual(json.loads(settings.last_sync_warnings), warnings)
		self.assertTrue(
			(settings.last_sync_status or "").startswith("ok"),
			f"warned-but-applied sync must still read 'ok ...' for the "
			f"dedup gate; got {settings.last_sync_status!r}",
		)

	def test_noop_reapply_does_not_clobber_the_last_real_verdict(self):
		"""A NO-OP apply (contract 1.10 `unchanged: true`) must LEAVE the previous
		verdict alone.

		The no-op path is side-effect-free by contract, so the fleet deliberately
		runs no probe there (a 1-token completion is a side effect) and reports
		subscription_status "unchecked" with warnings []. Persisting those would
		DISCARD the last real apply's verdict:

		  * a healthy "verified" silently decays to "unchecked" -- reads as a
		    regression the customer never caused (this is exactly what was seen
		    live: a redundant re-save turned a working ChatGPT subscription into
		    "unchecked"), and
		  * far worse, a genuine `model_unreachable` / `subscription_unverified`
		    warning is CLEARED, so a dead model looks healthy again after any
		    redundant re-save.

		Nothing about the running pool changed, so the previous verdict still
		describes it exactly.
		"""
		self._seed_pool()
		warnings = [
			{
				"code": "model_unreachable",
				"message": "claude-sonnet-4-6: the upstream rejected a 1-token probe",
			}
		]
		# 1) a REAL apply lands a definitive verdict + a real warning
		with patch(
			"jarvis.admin_client.post_update_llm_pool",
			return_value={"action": "pool-applied", "subscription_status": "verified", "warnings": warnings},
		):
			_enqueued_sync_via_admin_pool()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(settings.last_subscription_status, "verified")
		self.assertEqual(json.loads(settings.last_sync_warnings), warnings)

		# 2) a redundant re-save -> fleet short-circuits: unchanged, no probe
		with patch(
			"jarvis.admin_client.post_update_llm_pool",
			return_value={
				"action": "pool-applied",
				"unchanged": True,
				"subscription_status": "unchecked",
				"warnings": [],
			},
		):
			_enqueued_sync_via_admin_pool()

		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(
			settings.last_subscription_status,
			"verified",
			"a no-op must not downgrade a verified subscription to 'unchecked'",
		)
		self.assertEqual(
			json.loads(settings.last_sync_warnings),
			warnings,
			"a no-op must not CLEAR a real warning -- that hides a dead model",
		)
		# the sync itself still succeeded, and the dedup gate's "ok" prefix holds
		self.assertTrue((settings.last_sync_status or "").startswith("ok"))

	def test_pool_sync_contract_1_9_response_defaults_to_empty(self):
		"""A fleet on the pre-warnings contract (1.9) reports neither key -
		must default to "" / "[]" without raising (result is never assumed
		to carry these keys)."""
		self._seed_pool()
		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			_enqueued_sync_via_admin_pool()

		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(settings.last_subscription_status, "")
		self.assertEqual(settings.last_sync_warnings, "[]")

	def test_failed_pool_sync_clears_stale_subscription_status_and_warnings(self):
		"""A genuinely-terminal FAILED sync (auth/validation) must clear both
		fields even when a PRIOR successful apply had set them - a stale
		'verified' status must not linger next to a 'failed:' status the poller
		reads as broken.

		NB (F2): an AdminUnreachableError/timeout is NO LONGER a terminal failure
		- it converges to 'pending' and is reconciled, so this test now uses a
		genuine terminal error (AdminAuthError) to exercise the failed-clearing
		path. The unreachable->pending path is covered by
		test_pool_sync_unreachable_records_pending_not_failed."""
		from jarvis.exceptions import AdminAuthError

		self._seed_pool()
		with patch(
			"jarvis.admin_client.post_update_llm_pool",
			return_value={"action": "pool_update", "subscription_status": "verified", "warnings": []},
		):
			_enqueued_sync_via_admin_pool()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(settings.last_subscription_status, "verified")

		with patch("jarvis.admin_client.post_update_llm_pool", side_effect=AdminAuthError("bad token")):
			_enqueued_sync_via_admin_pool()

		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue((settings.last_sync_status or "").startswith("failed:"))
		self.assertEqual(
			settings.last_subscription_status, "", "a failed sync must clear the stale subscription_status"
		)
		self.assertEqual(settings.last_sync_warnings, "[]", "a failed sync must clear stale warnings")

	def test_redundant_skip_leaves_subscription_status_and_warnings_untouched(self):
		"""The pre-enqueue redundant-sync skip (_pool_sync_is_redundant) must
		leave subscription_status/warnings untouched, exactly like it leaves
		last_sync_status untouched - the container's last real apply is
		still the truth, nothing was pushed to it this time."""
		self._seed_pool()
		with patch(
			"jarvis.admin_client.post_update_llm_pool",
			return_value={
				"action": "pool_update",
				"subscription_status": "verified",
				"warnings": [{"code": "x", "message": "y"}],
			},
		):
			_enqueued_sync_via_admin_pool()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(settings.last_subscription_status, "verified")
		status_before = settings.last_subscription_status
		warnings_before = settings.last_sync_warnings

		# An unrelated re-save (no pool-relevant change, last sync "ok")
		# must skip the enqueue entirely (_pool_sync_is_redundant) and
		# leave both fields exactly as the last real apply left them.
		# Mirrors TestPoolSyncChangeDetection's mock seam (patch
		# _enqueue_pool_sync itself, not the admin call it would make).
		with patch.object(type(settings), "_enqueue_pool_sync") as mock_enqueue:
			settings.save()
		mock_enqueue.assert_not_called()

		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(settings.last_subscription_status, status_before)
		self.assertEqual(settings.last_sync_warnings, warnings_before)


class TestConvergenceReconcile(_RT3SettingsTestCase):
	"""Audit F2 (livelock) + C5 (applying-is-not-failure) + F5 (retry
	classification) + F1 (timeout ladder).

	An admin apply that is accepted-but-still-converging ("applying") or times
	out is recorded as PENDING (never terminal "failed"), and the bench converges
	to the durable success markers by polling admin get_connection's
	chat_readiness. Critically: llm_pool_synced_at (is_ready_for_chat's
	evidence-of-successful-apply gate) is stamped ONLY on a confirmed apply or a
	convergence "Ready" - never off an "applying" 200.
	"""

	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		settings.db_set("llm_pool_synced_at", None, update_modified=False)
		settings.db_set("last_sync_status", "", update_modified=False)
		frappe.db.commit()

	def _seed_pool(self):
		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			api_key="sk-conv-1",
			base_url="https://api.openai.com",
		)
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-3.5-turbo",
			tier="cheap",
			order=1,
			api_key="sk-conv-2",
			base_url="https://api.openai.com",
		)
		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			settings.save()
		# A clean baseline for the applying/timeout assertions below.
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_pool_synced_at", None, update_modified=False)
		frappe.db.commit()

	def _seed_admin_creds(self):
		"""Write an admin api_key into __Auth so reconcile_pending_llm_sync does
		not short-circuit on "un-onboarded". Deliberately does NOT commit: the
		__Auth row must stay inside the test transaction so FrappeTestCase's
		rollback cleans it up (a committed password write escapes rollback and
		pollutes the shared singleton for every later test - e.g. is_onboarded).
		Call it AFTER the plain-field commit so no later commit flushes it."""
		from frappe.utils.password import set_encrypted_password

		set_encrypted_password("Jarvis Settings", "Jarvis Settings", "test-admin-key", "jarvis_admin_api_key")

	# -- C5/P1-7: "applying" is pending, and must NOT stamp the marker --------

	def test_applying_result_records_pending_not_failed_and_no_marker(self):
		self._seed_pool()
		with (
			patch(
				"jarvis.admin_client.post_update_llm_pool",
				return_value={"action": "pool_update", "status": "applying"},
			),
			patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Configuring"}),
		):
			_enqueued_sync_via_admin_pool()
		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(
			(settings.last_sync_status or "").startswith("pending: admin applying"),
			f"an 'applying' apply must be pending, not failed; got {settings.last_sync_status!r}",
		)
		self.assertFalse(
			settings.llm_pool_synced_at,
			"llm_pool_synced_at must NOT be stamped off an 'applying' 200 - it is "
			"evidence of a SUCCESSFUL apply and gates chat readiness",
		)

	def test_applying_then_ready_converges_and_stamps_marker(self):
		self._seed_pool()
		with (
			patch(
				"jarvis.admin_client.post_update_llm_pool",
				return_value={"action": "pool_update", "status": "applying"},
			),
			patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}),
		):
			_enqueued_sync_via_admin_pool()
		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(
			(settings.last_sync_status or "").startswith("ok"),
			f"a converged apply must read ok; got {settings.last_sync_status!r}",
		)
		self.assertTrue(
			settings.llm_pool_synced_at, "convergence to chat_readiness Ready must stamp llm_pool_synced_at"
		)

	# -- F2: timeout/unreachable is pending+converge, never a lost apply -----

	def test_unreachable_then_ready_converges_and_stamps_marker(self):
		from jarvis.exceptions import AdminUnreachableError

		self._seed_pool()
		with (
			patch(
				"jarvis.admin_client.post_update_llm_pool", side_effect=AdminUnreachableError("read timeout")
			),
			patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}),
		):
			_enqueued_sync_via_admin_pool()
		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue((settings.last_sync_status or "").startswith("ok"))
		self.assertTrue(
			settings.llm_pool_synced_at,
			"an unreachable apply that the container actually landed must "
			"converge to ok+marker, not livelock at failed",
		)

	def test_unreachable_not_ready_records_pending_not_failed(self):
		from jarvis.exceptions import AdminUnreachableError

		self._seed_pool()
		with (
			patch(
				"jarvis.admin_client.post_update_llm_pool", side_effect=AdminUnreachableError("read timeout")
			),
			patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Configuring"}),
		):
			_enqueued_sync_via_admin_pool()
		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(
			(settings.last_sync_status or "").startswith("pending: admin applying"),
			f"unreachable must record pending for the reconcile, not failed; "
			f"got {settings.last_sync_status!r}",
		)
		self.assertFalse(settings.llm_pool_synced_at)

	# -- This fix (2026-07-23 out-of-quota trace): a DEFINITIVE rejection ----
	# wrapped in the same AdminUnreachableError class as a genuine timeout
	# must be recognised and recorded TERMINAL, not converged/pending.

	def test_admin_customer_facing_reason_extracts_the_wrapped_sentence(self):
		"""Unit-level: admin_client wraps a 5xx envelope message as "admin
		returned a {status} error: {msg}" - the extractor must strip that
		wrapper and return admin's own "Your ..." sentence underneath."""
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			_admin_customer_facing_reason,
		)

		self.assertEqual(
			_admin_customer_facing_reason(
				"admin returned a 502 error: Your OpenAI account has reached "
				"its usage limit. It resets in about 27 hours."
			),
			"Your OpenAI account has reached its usage limit. It resets in about 27 hours.",
		)

	def test_admin_customer_facing_reason_accepts_an_unwrapped_sentence(self):
		"""Not every caller goes through the "admin returned a NNN error: "
		wrapper (e.g. a direct AdminUnreachableError("Your ...") in a test, or
		a future call site) - the sentence alone must still be recognised."""
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			_admin_customer_facing_reason,
		)

		self.assertEqual(
			_admin_customer_facing_reason("Your OpenAI subscription was rejected. Reconnect the account."),
			"Your OpenAI subscription was rejected. Reconnect the account.",
		)

	def test_admin_customer_facing_reason_rejects_generic_technical_text(self):
		"""A real network failure / raw diagnostic must NOT be mistaken for a
		customer-facing sentence - only admin's own "Your ..." convention
		qualifies. Never take the converge-skip path for these."""
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			_admin_customer_facing_reason,
		)

		self.assertEqual(_admin_customer_facing_reason("read timeout"), "")
		self.assertEqual(
			_admin_customer_facing_reason("admin is unreachable; check network / service status"), ""
		)
		self.assertEqual(
			_admin_customer_facing_reason(
				"admin returned a 502 error: provision_failed: subscription-only "
				"pool has no usable route: cliproxy_listening=True"
			),
			"",
		)
		self.assertEqual(_admin_customer_facing_reason(""), "")
		self.assertEqual(_admin_customer_facing_reason(None), "")

	def test_unreachable_with_customer_facing_reason_records_failed_not_pending(self):
		"""The remaining gap this fix closes. admin's fleet layer raises
		errors.ProvisionError on a subscription-only pool's first activation
		when the probe comes back exhausted (fleet's hard gate) - that never
		converges (there is no reconcile that can make a quota-exhausted
		account "Ready" before its own reset time), so it must be recorded as
		a terminal "failed: <admin's own sentence>" instead of livelocking in
		"pending:" via the F2 converge path. get_connection must never even
		be consulted for this case."""
		from jarvis.exceptions import AdminUnreachableError

		self._seed_pool()
		msg = (
			"admin returned a 502 error: Your OpenAI account has reached its "
			"usage limit. It resets in about 27 hours."
		)
		with (
			patch("jarvis.admin_client.post_update_llm_pool", side_effect=AdminUnreachableError(msg)),
			patch("jarvis.admin_client.get_connection") as get_conn,
		):
			_enqueued_sync_via_admin_pool()
			get_conn.assert_not_called()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(
			settings.last_sync_status,
			"failed: Your OpenAI account has reached its usage limit. It resets in about 27 hours.",
		)
		self.assertFalse(settings.llm_pool_synced_at)
		self.assertEqual(settings.last_subscription_status, "", "must clear stale subscription_status")

	# -- jarvis #542: a rejection admin NAMED with a structured error.code ---
	# (not merely implied through its "Your ..." sentence) is terminal too.

	def test_rejected_pool_apply_records_failed_and_is_not_retried(self):
		"""A raw diagnostic ("unknown llm_provider: 'gemini'") is the single most
		useful thing the customer can be told, so it is surfaced verbatim behind
		a lead-in of our own. Nothing was persisted admin-side, so the transient
		retry and the converge poll are both pure waste here."""
		from jarvis.exceptions import AdminRejectedError

		self._seed_pool()
		rejection = AdminRejectedError(
			"admin returned a 502 error: unknown llm_provider: 'gemini'",
			code="FleetConfigError",
			detail="unknown llm_provider: 'gemini'",
		)
		with (
			patch("jarvis.admin_client.post_update_llm_pool", side_effect=rejection) as push,
			patch("jarvis.admin_client.get_connection") as get_conn,
		):
			_enqueued_sync_via_admin_pool()
			get_conn.assert_not_called()
			self.assertEqual(push.call_count, 1, "a permanent rejection must not burn the transient retry")
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(
			settings.last_sync_status,
			"failed: Your AI configuration was rejected: unknown llm_provider: 'gemini'",
		)
		self.assertFalse(settings.llm_pool_synced_at)
		self.assertEqual(settings.last_subscription_status, "", "must clear stale subscription_status")

	def test_rejected_pool_apply_keeps_admins_own_customer_sentence(self):
		"""When admin phrased the refusal itself (its "Your ..." convention) that
		sentence is already customer prose - it must pass through unchanged
		rather than picking up the raw-diagnostic lead-in, so a structurally
		classified rejection reads identically to the 2026-07-23 quota case."""
		from jarvis.exceptions import AdminRejectedError

		self._seed_pool()
		sentence = "Your OpenAI account has reached its usage limit. It resets in about 27 hours."
		with (
			patch(
				"jarvis.admin_client.post_update_llm_pool",
				side_effect=AdminRejectedError(
					f"admin returned a 502 error: {sentence}",
					code="PoolSpecRejected",
					detail=sentence,
				),
			),
			patch("jarvis.admin_client.get_connection") as get_conn,
		):
			_enqueued_sync_via_admin_pool()
			get_conn.assert_not_called()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(settings.last_sync_status, f"failed: {sentence}")

	# -- Scheduled safety net (reconcile_pending_llm_sync) -------------------

	def test_reconcile_stamps_marker_when_admin_reports_ready(self):
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			reconcile_pending_llm_sync,
		)

		# Pool mode is DERIVED from models[] - a forced proxy_active flag with an
		# empty pool is not a pool tenant (and an api-key pool's flag is 0 anyway).
		self._seed_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_pool_synced_at", None, update_modified=False)
		settings.db_set("last_sync_status", "pending: admin applying config", update_modified=False)
		frappe.db.commit()
		self._seed_admin_creds()  # after the commit; stays in the rolled-back txn
		with patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}):
			reconcile_pending_llm_sync()
		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(
			settings.llm_pool_synced_at, "the */5 reconcile must stamp the marker once admin reports Ready"
		)
		self.assertTrue((settings.last_sync_status or "").startswith("ok"))

	def test_reconcile_records_admins_reconnect_verdict_on_a_first_apply(self):
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			reconcile_pending_llm_sync,
		)

		self._seed_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_pool_synced_at", None, update_modified=False)
		settings.db_set("last_sync_status", "pending: admin applying config", update_modified=False)
		frappe.db.commit()
		self._seed_admin_creds()
		with patch(
			"jarvis.admin_client.get_connection", return_value={"chat_readiness": "ReconnectRequired"}
		):
			reconcile_pending_llm_sync()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(settings.last_sync_status, "failed: subscription needs re-authentication (blocked)")
		self.assertFalse(settings.llm_pool_synced_at)

	def test_reconcile_leaves_an_established_workspace_alone_on_reconnect(self):
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			reconcile_pending_llm_sync,
		)

		self._seed_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_pool_synced_at", frappe.utils.now(), update_modified=False)
		settings.db_set("last_sync_status", "pending: admin applying config", update_modified=False)
		frappe.db.commit()
		self._seed_admin_creds()
		with patch(
			"jarvis.admin_client.get_connection", return_value={"chat_readiness": "ReconnectRequired"}
		):
			reconcile_pending_llm_sync()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(settings.last_sync_status, "pending: admin applying config")

	def test_reconcile_does_not_stamp_while_a_switch_is_held(self):
		"""jarvis#1425 review (live e2e2, 2026-09-27): admin's "Ready" while a
		switch is held describes the PRE-switch config, not the held one -
		stamping "ok" here would strand the tenant on a status that does not
		match what it is actually serving. The switch's own released worker
		converges and stamps once it actually pushes."""
		from jarvis.chat import llm_switch
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			reconcile_pending_llm_sync,
		)

		self._seed_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_pool_synced_at", None, update_modified=False)
		settings.db_set("last_sync_status", "pending: admin applying config", update_modified=False)
		frappe.db.commit()
		self._seed_admin_creds()  # after the commit; stays in the rolled-back txn
		with (
			patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}),
			# jarvis#1425 review, fourth pass: the guard now reads
			# llm_switch.blocks_stamp() (True unless applied AND awaiting_admin -
			# a held-but-not-yet-applied switch always blocks), not a plain
			# is_active() check.
			patch.object(llm_switch, "blocks_stamp", return_value=True),
		):
			reconcile_pending_llm_sync()
		settings = frappe.get_single("Jarvis Settings")
		self.assertFalse(
			settings.llm_pool_synced_at, "a held switch must block the stamp even when admin reports Ready"
		)
		self.assertEqual(settings.last_sync_status, "pending: admin applying config")

	def test_reconcile_noop_when_not_ready(self):
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			reconcile_pending_llm_sync,
		)

		# Pool mode is DERIVED from models[] - a forced proxy_active flag with an
		# empty pool is not a pool tenant (and an api-key pool's flag is 0 anyway).
		self._seed_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("llm_pool_synced_at", None, update_modified=False)
		settings.db_set("last_sync_status", "pending: admin applying config", update_modified=False)
		frappe.db.commit()
		self._seed_admin_creds()  # after the commit; stays in the rolled-back txn
		with patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Configuring"}):
			reconcile_pending_llm_sync()
		settings = frappe.get_single("Jarvis Settings")
		self.assertFalse(settings.llm_pool_synced_at)
		self.assertTrue((settings.last_sync_status or "").startswith("pending:"))

	def test_reconcile_stamps_direct_marker_for_unproven_direct_tenant(self):
		"""Round-4 R4-P0-6 direct analogue of the unproven-pool re-probe: a
		single-model tenant whose FIRST apply never stamped llm_direct_synced_at
		(stuck at pending/failed) is re-probed, and admin Ready stamps the direct
		marker so is_ready_for_chat stops reporting llm_provisioning."""
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			reconcile_pending_llm_sync,
		)

		settings = frappe.get_single("Jarvis Settings")
		settings.db_set(
			{
				"proxy_active": 0,
				"llm_auth_mode": "api_key",
				"llm_provider": "openai_compat",
				"llm_model": "gpt-4o",
				"llm_direct_synced_at": None,
				"last_sync_status": "failed: admin briefly unreachable",
			},
			update_modified=False,
		)
		frappe.db.commit()
		self._seed_admin_creds()  # after the commit; stays in the rolled-back txn
		with patch("jarvis.admin_client.get_connection", return_value={"chat_readiness": "Ready"}):
			reconcile_pending_llm_sync()
		settings = frappe.get_single("Jarvis Settings")
		self.assertTrue(
			settings.llm_direct_synced_at,
			"the */5 reconcile must stamp the DIRECT marker once admin reports Ready",
		)
		self.assertTrue((settings.last_sync_status or "").startswith("ok"))

	def test_reconcile_treats_an_unconfigured_subscription_tenant_as_nothing_to_converge(self):
		"""jarvis#755 review: direct_leg_configured used to key on bare models[]
		presence (bool(settings.get("models"))), so a leftover row that is
		disabled, or has no connected account, still read as "configured" and
		got re-polled forever even though there is nothing to converge. Patches
		has_configured_subscription_model directly - the exact predicate that
		changed - rather than fighting the models[]-table save/validate
		pipeline to construct a disabled row."""
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			reconcile_pending_llm_sync,
		)

		settings = frappe.get_single("Jarvis Settings")
		settings.db_set(
			{
				"llm_auth_mode": "subscription",
				"llm_pool_synced_at": None,
				"llm_direct_synced_at": None,
				"last_sync_status": "failed: admin briefly unreachable",
			},
			update_modified=False,
		)
		frappe.db.commit()
		self._seed_admin_creds()  # after the commit; stays in the rolled-back txn
		with (
			patch("jarvis.jarvis.pool_serialize.has_configured_subscription_model", return_value=False),
			patch("jarvis.admin_client.get_connection") as m,
		):
			reconcile_pending_llm_sync()
			m.assert_not_called()

	def test_reconcile_leaves_a_healthy_tenant_alone(self):
		"""Inert on a healthy fleet: an 'ok' tenant is never re-stamped.

		It IS probed, which this used to assert it was not. The disconnect leg
		(#534) has to ask admin about a connected-looking workspace, because a bench
		that lost a disconnect mid-flight looks exactly like a working one from the
		inside - that indistinguishability is the whole defect. What must stay true
		is that the answer changes nothing here, which is what this now pins.
		"""
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			reconcile_pending_llm_sync,
		)

		self._seed_pool()
		settings = frappe.get_single("Jarvis Settings")
		synced_at = frappe.utils.now()
		settings.db_set("llm_pool_synced_at", synced_at, update_modified=False)
		settings.db_set("last_sync_status", "ok (pool_update via admin)", update_modified=False)
		frappe.db.commit()
		self._seed_admin_creds()  # after the commit; stays in the rolled-back txn
		with patch(
			"jarvis.admin_client.get_connection",
			return_value={"chat_readiness": "Ready", "chat_readiness_reason": ""},
		):
			reconcile_pending_llm_sync()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(settings.last_sync_status, "ok (pool_update via admin)")
		self.assertEqual(str(settings.llm_pool_synced_at), str(synced_at))
		self.assertEqual(len(settings.get("models") or []), 2)

	def test_reconcile_never_probes_a_tenant_with_nothing_to_converge(self):
		"""The cost gate on the disconnect leg. A workspace holding no credential
		cannot be the losing half of a split disconnect and has no pending apply, so
		the */5 tick must cost admin nothing at all for it."""
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import (
			reconcile_pending_llm_sync,
		)

		self._clear_models()
		settings = frappe.get_single("Jarvis Settings")
		for field in ("llm_provider", "llm_model", "llm_api_key"):
			settings.db_set(field, "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("llm_pool_synced_at", None, update_modified=False)
		settings.db_set("llm_direct_synced_at", None, update_modified=False)
		settings.db_set("last_sync_status", "disconnected", update_modified=False)
		frappe.db.commit()
		self._seed_admin_creds()  # after the commit; stays in the rolled-back txn
		with patch("jarvis.admin_client.get_connection") as m:
			reconcile_pending_llm_sync()
		m.assert_not_called()

	# -- F5: a re-save after a NON-ok sync forces a full restart apply -------

	def test_classify_forces_restart_when_last_sync_not_ok(self):
		s = frappe.get_single("Jarvis Settings")
		s.llm_provider = "OpenAI"
		s.llm_model = "gpt-4o"
		s.llm_base_url = ""
		s.flags.force_admin_sync = False
		s.flags.llm_auth_mode_changed = False
		s.flags.llm_api_key_changed = False
		before = frappe._dict(llm_provider="OpenAI", llm_model="gpt-4o", llm_base_url="")

		s.last_sync_status = "failed: admin unreachable: x"
		with patch.object(type(s), "get_doc_before_save", return_value=before):
			self.assertEqual(
				s._classify_llm_change(),
				"restart",
				"a re-save of identical creds after a FAILED sync must re-run the full apply (F5), not no-op",
			)

		# Mirror image: an unchanged save after an OK sync stays a no-op.
		s.last_sync_status = "ok (restart via admin)"
		with patch.object(type(s), "get_doc_before_save", return_value=before):
			self.assertIsNone(
				s._classify_llm_change(), "an unchanged re-save after an OK sync must remain a no-op"
			)

	# -- F1: the timeout ladder + both apply legs ride DEFAULT_TIMEOUT_S -----

	def test_default_timeout_is_150_and_apply_legs_use_it(self):
		from jarvis import admin_client

		self.assertEqual(
			admin_client.DEFAULT_TIMEOUT_S,
			150,
			"bench->admin budget must sit above the 100s admin->agent leg",
		)
		captured = []

		def _cap(path, body, *, timeout_s=admin_client.DEFAULT_TIMEOUT_S):
			captured.append(timeout_s)
			return {}

		with patch("jarvis.admin_client._post", side_effect=_cap):
			admin_client.post_update_llm_pool(spec={}, api_keys={}, oauth_blobs={})
			admin_client.post_update_llm_creds(provider="p", model="m", base_url="", api_key="k")
		self.assertEqual(captured, [150, 150], "both interactive apply legs must ride DEFAULT_TIMEOUT_S=150")


# ---------------------------------------------------------------------------
# Pool-sync change detection: the pool analog of _classify_llm_change.
#
# Before this gate, EVERY save of Jarvis Settings while proxy_active - pattern-
# learning windows, any unrelated field - re-POSTed the full
# pool spec + secrets to admin. on_update now skips _enqueue_pool_sync only
# when (a) a doc_before_save exists, (b) the pool-relevant snapshot
# (_pool_state_snapshot) is identical, and (c) last_sync_status starts with
# "ok" - so a failed sync stays retryable by re-saving.
# ---------------------------------------------------------------------------


class TestPoolSyncChangeDetection(_RT3SettingsTestCase):
	def setUp(self):
		super().setUp()
		self._clear_models()
		_reset_settings()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("preset", "", update_modified=False)
		settings.db_set("proxy_active", 0, update_modified=False)
		settings.db_set("proxy_recommended", 0, update_modified=False)
		frappe.db.commit()

	def _save_two_model_pool(self):
		"""Establish a synced 2-model pool: proxy_active=1, status 'ok ...'."""
		from unittest.mock import patch

		settings = frappe.get_single("Jarvis Settings")
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-4o",
			tier="strong",
			order=0,
			api_key="sk-diff-key-1",
			base_url="https://api.openai.com",
		)
		_add_model_row(
			settings,
			provider="openai_compat",
			model="gpt-3.5-turbo",
			tier="cheap",
			order=1,
			api_key="sk-diff-key-2",
			base_url="https://api.openai.com",
		)
		with patch("jarvis.admin_client.post_update_llm_pool", return_value={"action": "pool_update"}):
			settings.save()
		settings = frappe.get_single("Jarvis Settings")
		# Pre-condition shared by every test here: the pool applied cleanly.
		assert (settings.last_sync_status or "").startswith("ok"), (
			f"fixture: expected ok status, got {settings.last_sync_status!r}"
		)
		return settings

	# ------------------------------------------------------------------ #
	# (a) no-change save -> NO enqueue, status left alone
	# ------------------------------------------------------------------ #

	def test_unchanged_save_skips_pool_sync_enqueue(self):
		"""A save that changes nothing pool-relevant while the last sync is
		'ok ...' must NOT enqueue a pool sync, and must leave
		last_sync_status untouched (no 'pending:' write)."""
		from unittest.mock import patch

		self._save_two_model_pool()
		settings = frappe.get_single("Jarvis Settings")
		status_before = settings.last_sync_status

		with patch.object(type(settings), "_enqueue_pool_sync") as mock_enqueue:
			settings.save()

		mock_enqueue.assert_not_called()
		settings = frappe.get_single("Jarvis Settings")
		self.assertEqual(
			settings.last_sync_status, status_before, "skipping must leave last_sync_status alone"
		)

	# ------------------------------------------------------------------ #
	# (b) pool-relevant change -> enqueue fires
	# ------------------------------------------------------------------ #

	def test_model_row_change_enqueues_pool_sync(self):
		from unittest.mock import patch

		self._save_two_model_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.models[1].model = "gpt-4o-mini"

		with patch.object(type(settings), "_enqueue_pool_sync") as mock_enqueue:
			settings.save()

		mock_enqueue.assert_called_once()

	def test_same_length_api_key_rotation_enqueues_pool_sync(self):
		"""Regression guard for the snapshot's capture point: a freshly-typed
		api_key of the SAME LENGTH as the old one masks to an identical
		'*'*len string by on_update time, so a snapshot taken there would
		read the rotation as 'unchanged' and silently drop the push. The
		snapshot is captured in validate() (pre-masking), where the new
		plaintext never equals the stored mask."""
		from unittest.mock import patch

		self._save_two_model_pool()
		settings = frappe.get_single("Jarvis Settings")
		# Same length as the stored "sk-diff-key-1".
		settings.models[0].api_key = "sk-diff-key-9"

		with patch.object(type(settings), "_enqueue_pool_sync") as mock_enqueue:
			settings.save()

		mock_enqueue.assert_called_once()

	# ------------------------------------------------------------------ #
	# (c) unchanged save while last sync FAILED -> still enqueues (retry)
	# ------------------------------------------------------------------ #

	def test_unchanged_save_with_failed_status_still_enqueues(self):
		"""A failed sync must always be retryable by re-saving, even with an
		identical pool config."""
		from unittest.mock import patch

		self._save_two_model_pool()
		settings = frappe.get_single("Jarvis Settings")
		settings.db_set("last_sync_status", "failed: admin unreachable: boom", update_modified=False)
		frappe.db.commit()

		settings = frappe.get_single("Jarvis Settings")
		with patch.object(type(settings), "_enqueue_pool_sync") as mock_enqueue:
			settings.save()

		mock_enqueue.assert_called_once()


class TestLeavingPoolModeConvergence(FrappeTestCase):
	"""jarvis#550: a shrink out of pool mode must still converge the container.

	Removing a NON-PRIMARY model flips compute_pool_mode off, which routed the
	save to the single-model leg. There _classify_llm_change compares only the
	legacy mirror fields, and those are mirrored from models[0], so nothing it
	looks at changed and it returned "reload" (rotate the secret file only).
	Admin kept the old llm_pool_config, agent configuration kept declaring the removed
	provider, and its llm_key_N.key stayed on disk.

	These build settings-like objects in memory. Nothing here may touch the DB:
	the pre-existing fixture in test_admin_client.py that commits and calls
	remove_encrypted_password has already destroyed a real site's credentials
	(jarvis#566).
	"""

	def _leaving(self, before_rows, after_rows, before_pool_synced_at=None):
		from unittest.mock import Mock

		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import JarvisSettings

		before_doc = _make_settings_with_models(before_rows) if before_rows is not None else None
		if before_doc is not None and before_pool_synced_at is not None:
			before_doc.llm_pool_synced_at = before_pool_synced_at
		doc = _make_settings_with_models(after_rows)
		doc.get_doc_before_save = Mock(return_value=before_doc)
		return JarvisSettings._is_leaving_pool_mode(doc)

	def test_dropping_two_models_to_one_is_leaving_pool_mode(self):
		"""The reported repro: remove the non-primary of a 2-model pool."""
		before = [_api_key_model(order=0), _api_key_model(model="gemini-3.6-flash", order=1)]
		self.assertTrue(self._leaving(before, [_api_key_model(order=0)]))

	def test_first_ever_save_is_not_leaving_pool_mode(self):
		"""No before-doc means nothing was left, so the ordinary leg applies."""
		self.assertFalse(self._leaving(None, [_api_key_model(order=0)]))

	def test_single_model_edit_is_not_leaving_pool_mode(self):
		"""A tenant that was never a pool must keep the single-model leg."""
		self.assertFalse(self._leaving([_api_key_model(order=0)], [_api_key_model(order=0)]))

	def test_removing_the_last_subscription_is_leaving_pool_mode(self):
		"""An ALREADY-PROVISIONED lone subscription is pool mode, so dropping it
		also has to converge.

		This is the transition that tears the Bifrost and CLIProxyAPI sidecars
		down, which only the /llm-pool leg does. Stamps llm_pool_synced_at on the
		before-doc (jarvis#715's retroactivity gate, jarvis#755 review): without
		it a lone subscription with no sync history reads as
		_lone_direct_capable and compute_pool_mode(before) is False, which would
		make this indistinguishable from test_single_model_edit_is_not_leaving_
		pool_mode's "never was a pool" case - the whole point of this test is a
		tenant that GENUINELY was on the pool leg.
		"""
		before = [_subscription_model(order=0, accounts=[_account()])]
		self.assertTrue(
			self._leaving(before, [_api_key_model(order=0)], before_pool_synced_at="2026-08-01 00:00:00")
		)

	def test_removing_a_fresh_never_synced_lone_subscription_is_not_leaving_pool_mode(self):
		"""The complement of the test above: a lone subscription that never
		synced through the pool leg (jarvis#715's _lone_direct_capable shape)
		was never a pool to begin with, so dropping it tears down nothing and
		must take the ordinary single-model leg like any other direct-to-direct
		edit."""
		before = [_subscription_model(order=0, accounts=[_account()])]
		self.assertFalse(self._leaving(before, [_api_key_model(order=0)]))

	def test_teardown_push_is_allowed_past_the_pool_mode_gate(self):
		"""The worker must not skip the job whose whole purpose is the teardown."""
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import _pool_spec_pushable

		one_model = _make_settings_with_models([_api_key_model(order=0)])
		# Without the flag this is exactly the "no longer a pool" skip that let
		# the stale container config survive.
		self.assertFalse(_pool_spec_pushable(one_model, False))
		self.assertTrue(_pool_spec_pushable(one_model, True))

	def test_teardown_push_still_refuses_an_empty_spec(self):
		"""llm_proxy.validate rejects an empty pool, so never send one."""
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import _pool_spec_pushable

		none_enabled = _make_settings_with_models([_api_key_model(order=0, enabled=0)])
		self.assertFalse(_pool_spec_pushable(none_enabled, True))
		self.assertFalse(_pool_spec_pushable(_make_settings_with_models([]), True))

	def test_a_real_pool_is_pushable_without_the_flag(self):
		"""The ordinary path is unchanged."""
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import _pool_spec_pushable

		pool = _make_settings_with_models([_api_key_model(order=0), _api_key_model(model="glm-4.7", order=1)])
		self.assertTrue(_pool_spec_pushable(pool, False))


class TestPushDirectSubscriptionBlobNoMatchInvariant(FrappeTestCase):
	"""jarvis#755 review: _push_direct_subscription_blob's docstring promises it
	raises rather than silently skipping the push when its "exactly one enabled
	subscription model" invariant is violated. A NO-MATCH loop (every row
	disabled, or none is a subscription) used to fall off the end and return
	None instead - the caller would then push /llm-creds with auth:"oauth"
	against an auth store nothing was ever written to."""

	def test_raises_when_no_enabled_subscription_row_matches(self):
		from jarvis import admin_client
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import JarvisSettings

		settings = _make_settings_with_models(
			[_subscription_model(order=0, enabled=0, accounts=[_account()])]
		)
		with self.assertRaises(admin_client.AdminValidationError):
			JarvisSettings._push_direct_subscription_blob(settings)

	def test_raises_when_models_is_empty(self):
		from jarvis import admin_client
		from jarvis.jarvis.doctype.jarvis_settings.jarvis_settings import JarvisSettings

		settings = _make_settings_with_models([])
		with self.assertRaises(admin_client.AdminValidationError):
			JarvisSettings._push_direct_subscription_blob(settings)


class TestLoneDirectHandoverDue(FrappeTestCase):
	"""jarvis#1425: a workspace that already synced through the pool leg but is
	now down to ONE ChatGPT account is due for the fleet handover onto the
	direct leg, instead of sitting on the proxy forever behind
	_lone_direct_capable's non-retroactivity gate (jarvis#715/#755)."""

	def _settings(self, *, upstream="openai", synced=True, models_rows=None):
		rows = (
			models_rows
			if models_rows is not None
			else [_subscription_model(order=0, accounts=[_account(upstream=upstream)])]
		)
		settings = _make_settings_with_models(rows)
		if synced:
			settings.llm_pool_synced_at = "2026-08-01 00:00:00"
		return settings

	def test_due_for_a_synced_lone_chatgpt_account(self):
		from jarvis.jarvis.pool_serialize import _lone_direct_capable, lone_direct_handover_due

		settings = self._settings(upstream="openai", synced=True)
		self.assertTrue(lone_direct_handover_due(settings))
		# Regression: the sync stamp keeps this OFF the direct-capable exception.
		self.assertFalse(_lone_direct_capable(settings))

	def test_not_due_without_the_pool_sync_stamp(self):
		"""A fresh connect takes the direct leg already (_lone_direct_capable), so
		there is nothing to hand over."""
		from jarvis.jarvis.pool_serialize import _lone_direct_capable, lone_direct_handover_due

		settings = self._settings(upstream="openai", synced=False)
		self.assertFalse(lone_direct_handover_due(settings))
		self.assertTrue(_lone_direct_capable(settings))

	def test_not_due_for_a_synced_lone_claude_account(self):
		"""Claude plans always sync through the pool leg and already run without a
		proxy, so they are excluded even though the shape otherwise matches."""
		from jarvis.jarvis.pool_serialize import _lone_direct_capable, lone_direct_handover_due

		settings = self._settings(upstream="anthropic", synced=True)
		self.assertFalse(lone_direct_handover_due(settings))
		self.assertFalse(_lone_direct_capable(settings))

	def test_not_due_for_two_accounts_on_the_one_model(self):
		from jarvis.jarvis.pool_serialize import _lone_direct_capable, lone_direct_handover_due

		settings = self._settings(
			models_rows=[
				_subscription_model(order=0, accounts=[_account(), _account(account_ref="ACC_002")])
			],
			synced=True,
		)
		self.assertFalse(lone_direct_handover_due(settings))
		self.assertFalse(_lone_direct_capable(settings))

	def test_not_due_for_two_enabled_models(self):
		from jarvis.jarvis.pool_serialize import _lone_direct_capable, lone_direct_handover_due

		settings = self._settings(
			models_rows=[
				_subscription_model(order=0, accounts=[_account()]),
				_subscription_model(order=1, model="gpt-5.6", accounts=[_account(account_ref="ACC_002")]),
			],
			synced=True,
		)
		self.assertFalse(lone_direct_handover_due(settings))
		self.assertFalse(_lone_direct_capable(settings))

	def test_not_due_with_a_preset(self):
		"""A preset always routes through the pool leg."""
		from jarvis.jarvis.pool_serialize import _lone_direct_capable, lone_direct_handover_due

		settings = self._settings(synced=True)
		settings.preset = "some-preset"
		self.assertFalse(lone_direct_handover_due(settings))
		self.assertFalse(_lone_direct_capable(settings))

	def test_not_due_for_an_upstream_with_no_fleet_renderer(self):
		"""xai has no fleet-template arm today (_upstream_has_renderer)."""
		from jarvis.jarvis.pool_serialize import _lone_direct_capable, lone_direct_handover_due

		settings = self._settings(upstream="xai", synced=True)
		self.assertFalse(lone_direct_handover_due(settings))
		self.assertFalse(_lone_direct_capable(settings))


class TestNativeClaudePickRouting(unittest.TestCase):
	"""An explicit Claude-plan pick routes to the claude-cli runtime with the provider
	prefix, for ANY Anthropic subscription-tier id, not only the saved row.

	Pure in-memory: no pool is saved (saving one clobbers the developer's site)."""

	_ANTHROPIC_TIER = ["claude-opus-5", "claude-sonnet-5"]

	def _settings(self, *, claude_leg: bool, api_key_row: str = ""):
		rows = [frappe._dict(model="gpt-5.6-terra", enabled=1, credential_type="subscription")]
		if claude_leg:
			rows.append(frappe._dict(model="claude-opus-5", enabled=1, credential_type="subscription"))
		if api_key_row:
			rows.append(
				frappe._dict(model=api_key_row, enabled=1, credential_type="api_key", provider="anthropic")
			)
		return frappe._dict(models=rows, proxy_active=1, llm_auth_mode="subscription")

	def _resolve(self, override: str, *, claude_leg: bool = True, api_key_row: str = ""):
		from jarvis.chat import turn_handler as th

		settings = self._settings(claude_leg=claude_leg, api_key_row=api_key_row)
		with (
			patch.object(th.frappe, "get_single", return_value=settings),
			patch.object(th, "compute_pool_mode", return_value=True),
			patch.object(th, "has_native_claude_subscription", return_value=claude_leg),
			# The Anthropic subscription tier under test, injected the way the catalog
			# delivers it (rows), since the module no longer carries a seed literal.
			patch(
				"jarvis._subscription_models._subscription_rows",
				return_value={
					"OpenAI": [{"model_id": "gpt-5.6-terra", "tier": "subscription", "sort_order": 0}],
					"Anthropic": [
						{"model_id": m, "tier": "subscription", "sort_order": i}
						for i, m in enumerate(self._ANTHROPIC_TIER)
					],
				},
			),
		):
			return th._resolve_model_and_provider(frappe._dict(model_override=override))

	def test_catalog_claude_id_beyond_the_saved_row_routes_to_the_plan(self):
		self.assertEqual(self._resolve("claude-sonnet-5"), ("claude-sonnet-5", "anthropic"))

	def test_saved_claude_row_is_prefixed_too(self):
		self.assertEqual(self._resolve("claude-opus-5"), ("claude-opus-5", "anthropic"))

	def test_saved_proxy_row_names_the_bifrost_door_next_to_a_claude_plan(self):
		"""jarvis#1999: with the Claude plan as the pool head the agent's default provider
		is ``anthropic``, so a bare ChatGPT id ran on the Claude CLI and failed. The pick
		names the Bifrost door instead."""
		self.assertEqual(self._resolve("gpt-5.6-terra"), ("gpt-5.6-terra", "openai_compat"))

	def test_saved_proxy_row_stays_bare_without_a_claude_plan(self):
		self.assertEqual(self._resolve("gpt-5.6-terra", claude_leg=False), ("gpt-5.6-terra", None))

	def test_unsaved_proxy_catalog_id_still_lets_the_pool_route(self):
		self.assertEqual(self._resolve("gpt-5.6-sol"), ("", None))

	def test_claude_id_without_a_claude_leg_lets_the_pool_route(self):
		self.assertEqual(self._resolve("claude-sonnet-5", claude_leg=False), ("", None))

	def test_anthropic_api_key_row_is_not_hijacked_onto_the_plan(self):
		"""A tenant may keep a Claude plan AND a separate Anthropic API-key row; the
		same ids exist in both catalog tiers. A pin of the API-key row's model must
		route to that row (bare id, agent-direct provider), never to the plan."""
		self.assertEqual(
			self._resolve("claude-sonnet-5", api_key_row="claude-sonnet-5"), ("claude-sonnet-5", None)
		)
		# The plan row and an unsaved plan id keep routing to the plan.
		self.assertEqual(
			self._resolve("claude-opus-5", api_key_row="claude-sonnet-5"), ("claude-opus-5", "anthropic")
		)
		self._ANTHROPIC_TIER = ["claude-opus-5", "claude-sonnet-5", "claude-opus-4-8"]
		self.assertEqual(
			self._resolve("claude-opus-4-8", api_key_row="claude-sonnet-5"),
			("claude-opus-4-8", "anthropic"),
		)

	def test_session_patch_carries_the_provider_prefix(self):
		from jarvis.chat import turn_handler as th

		with patch.object(th, "_session_model_for", return_value=("claude-sonnet-5", "anthropic")):
			self.assertEqual(th._session_model_patch(frappe._dict()), (True, "anthropic/claude-sonnet-5"))


def setUpModule():
	from jarvis.tests._gateway_fixtures import install_synthetic_runtime_profile

	install_synthetic_runtime_profile()
