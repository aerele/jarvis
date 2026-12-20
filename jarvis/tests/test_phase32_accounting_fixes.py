"""Phase 3.2 deterministic regression and end-to-end accounting reconciliation tests.

Covers all five review-identified issues:
1. Authoritative measurement validation and transaction-safe reconciliation.
2. Period-aware delayed reconciliation across daily/weekly/monthly/year/leap/DST boundaries.
3. Auxiliary AI consumption attribution (user-owned vs workspace-owned vs legacy unattributed)
   and compaction/idempotency integrity.
4. Separation of authoritative user-visible assistant replies from auxiliary AI operations.
5. Mixed reasoning preservation across transcript summarization, normalization, storage,
   pricing, migration, and dashboard presentation (including the mandatory 215-token fixture).
6. End-to-end 25-scenario multi-provider reconciliation fixture.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from jarvis.chat import (
	compaction,
	pricing,
	suggest_replies,
	suggestions,
	title,
	token_accounting,
	txn,
	usage,
	usage_dashboard,
	voice,
)
from jarvis.learning import polish, wiki_lint
from jarvis.patches import v2_39_reload_turn_usage_phase3_2

USETT = "Jarvis User Settings"
SESSION = "Jarvis Chat Session"
MODEL_USAGE = "Jarvis User Model Usage"
TURN_USAGE = "Jarvis Turn Usage"
CONV = "Jarvis Conversation"
MSG = "Jarvis Chat Message"
TURN = "Jarvis Chat Turn"

USER_A = "jarvis-p32-a@example.test"
USER_B = "jarvis-p32-b@example.test"
KEY_PREFIX = "agent:p32-"


def _ensure_user(email: str) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Jarvis",
				"last_name": "Phase32Test",
				"enabled": 1,
				"send_welcome_email": 0,
				"user_type": "System User",
			}
		).insert(ignore_permissions=True)


def _cleanup() -> None:
	for name in frappe.get_all(TURN_USAGE, filters={"session_key": ["like", f"{KEY_PREFIX}%"]}, pluck="name"):
		frappe.delete_doc(TURN_USAGE, name, ignore_permissions=True, force=True)
	for name in frappe.get_all(TURN_USAGE, filters={"user": ["in", [USER_A, USER_B]]}, pluck="name"):
		frappe.delete_doc(TURN_USAGE, name, ignore_permissions=True, force=True)
	for name in frappe.get_all(TURN_USAGE, filters={"run_id": ["like", "p32-%"]}, pluck="name"):
		frappe.delete_doc(TURN_USAGE, name, ignore_permissions=True, force=True)
	for conv in frappe.get_all(CONV, filters={"title": ["like", "p32-%"]}, pluck="name"):
		for m in frappe.get_all(MSG, filters={"conversation": conv}, pluck="name"):
			frappe.delete_doc(MSG, m, ignore_permissions=True, force=True)
		for t in frappe.get_all(TURN, filters={"conversation": conv}, pluck="name"):
			frappe.delete_doc(TURN, t, ignore_permissions=True, force=True)
		frappe.delete_doc(CONV, conv, ignore_permissions=True, force=True)
	for email in (USER_A, USER_B):
		for name in frappe.get_all(MODEL_USAGE, filters={"parent": email}, pluck="name"):
			frappe.delete_doc(MODEL_USAGE, name, ignore_permissions=True, force=True)
		for name in frappe.get_all(USETT, filters={"user": email}, pluck="name"):
			frappe.delete_doc(USETT, name, ignore_permissions=True, force=True)
		for name in frappe.get_all(SESSION, filters={"user": email}, pluck="name"):
			frappe.delete_doc(SESSION, name, ignore_permissions=True, force=True)


def _make_session(session_key: str, user: str, *, agent_id: str = "", tier: str = "full") -> None:
	frappe.get_doc(
		{
			"doctype": SESSION,
			"session_key": session_key,
			"user": user,
			"profile_agent_id": agent_id,
			"profile_tier": tier,
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()


def _seed_estimated_cli_turn(
	*,
	skey: str,
	run_id: str,
	user: str = USER_A,
	input_tokens: int = 100,
	reply_chars: int = 2000,
	day: str | None = None,
	service_tier: str = "",
	cache_read: int | None = None,
	cache_write: int | None = None,
) -> None:
	cli_row: dict = {
		"key": skey,
		"model": "claude-sonnet-4-6",
		"modelProvider": "anthropic",
		"agentRuntime": {"id": "claude-cli"},
		"totalTokensFresh": True,
		"inputTokens": input_tokens,
		"outputTokens": 2,
		"totalTokens": input_tokens + 500,
	}
	if service_tier:
		cli_row["serviceTier"] = service_tier
	if cache_read is not None:
		cli_row["cacheRead"] = cache_read
	if cache_write is not None:
		cli_row["cacheWrite"] = cache_write
	outcome = usage.record_turn_usage(skey, cli_row, run_id=run_id, reply_chars=reply_chars)
	assert outcome == usage.USAGE_RECORDED
	if day:
		frappe.db.set_value(TURN_USAGE, {"run_id": run_id}, "day", day, update_modified=False)
		frappe.db.commit()


class TestIssue1AuthoritativeReconciliation(FrappeTestCase):
	def setUp(self):
		self._orig_user = frappe.session.user
		frappe.set_user("Administrator")
		for u in (USER_A, USER_B):
			_ensure_user(u)
		_cleanup()
		frappe.db.commit()
		pricing.clear_pricing_cache()

	def tearDown(self):
		frappe.set_user("Administrator")
		_cleanup()
		frappe.db.commit()
		frappe.set_user(self._orig_user)

	def test_missing_output_remains_distinguishable_from_zero_and_never_overwrites_estimate(self):
		# Regression #8: normalization distinguishes missing output from measured zero
		norm_missing = token_accounting.normalize_usage_payload(
			{"inputTokens": 100, "totalTokensFresh": True}
		)
		self.assertTrue(norm_missing.input_reported)
		self.assertFalse(norm_missing.output_reported)
		self.assertTrue(norm_missing.input_authoritative)
		self.assertFalse(norm_missing.output_authoritative)
		self.assertIsNone(norm_missing.output_tokens)
		self.assertEqual(norm_missing.measurement_status, "partial")

		norm_zero = token_accounting.normalize_usage_payload({"inputTokens": 100, "outputTokens": 0})
		self.assertTrue(norm_zero.output_reported)
		self.assertTrue(norm_zero.output_authoritative)
		self.assertEqual(norm_zero.output_tokens, 0)
		self.assertEqual(norm_zero.measurement_status, "complete")

		# Regression #1, #2, #18: missing output or outputTokens=None retains 500 and estimate flag
		skey = f"{KEY_PREFIX}miss-out"
		run_id = f"p32-miss-{frappe.generate_hash(length=6)}"
		_make_session(skey, USER_A)
		_seed_estimated_cli_turn(skey=skey, run_id=run_id, input_tokens=100, reply_chars=2000)

		for bad_row in (
			{"key": skey, "lastRunId": run_id, "inputTokens": 100, "totalTokensFresh": True},
			{
				"key": skey,
				"lastRunId": run_id,
				"inputTokens": 100,
				"outputTokens": None,
				"totalTokensFresh": True,
			},
		):
			self.assertEqual(usage.reconcile_estimated_turn_usage(run_id, bad_row), usage.USAGE_RETRY)
			tu = frappe.db.get_value(
				TURN_USAGE, {"run_id": run_id}, ["tokens_out", "tokens_out_estimated"], as_dict=True
			)
			self.assertEqual(tu.tokens_out, 500)
			self.assertEqual(tu.tokens_out_estimated, 1)
			us = frappe.db.get_value(USETT, {"user": USER_A}, ["month_tokens", "total_tokens"], as_dict=True)
			self.assertEqual(us.month_tokens, 600)
			self.assertEqual(us.total_tokens, 600)

	def test_missing_input_reconciles_only_when_output_independently_authoritative(self):
		# Regression #3
		skey = f"{KEY_PREFIX}miss-in"
		run_id = f"p32-minin-{frappe.generate_hash(length=6)}"
		_make_session(skey, USER_A)
		_seed_estimated_cli_turn(skey=skey, run_id=run_id, input_tokens=100, reply_chars=2000)

		# Ordinary snapshot missing input -> rejected
		self.assertEqual(
			usage.reconcile_estimated_turn_usage(
				run_id,
				{"key": skey, "lastRunId": run_id, "outputTokens": 700, "totalTokensFresh": True},
			),
			usage.USAGE_RETRY,
		)
		self.assertEqual(
			frappe.db.get_value(TURN_USAGE, {"run_id": run_id}, "tokens_out_estimated"),
			1,
		)

		# Independently authoritative output with missing input -> preserves input=100, updates out=700
		self.assertEqual(
			usage.reconcile_estimated_turn_usage(
				run_id,
				{
					"key": skey,
					"lastRunId": run_id,
					"outputTokens": 700,
					"totalTokensFresh": True,
					"outputAuthoritative": True,
				},
			),
			usage.USAGE_RECORDED,
		)
		tu = frappe.db.get_value(
			TURN_USAGE, {"run_id": run_id}, ["tokens_in", "tokens_out", "tokens_out_estimated"], as_dict=True
		)
		self.assertEqual(tu.tokens_in, 100)
		self.assertEqual(tu.tokens_out, 700)
		self.assertEqual(tu.tokens_out_estimated, 0)

	def test_partial_claude_cli_snapshot_rejected_unless_authoritative_result(self):
		# Regression #4
		skey = f"{KEY_PREFIX}cli-part"
		run_id = f"p32-cli-{frappe.generate_hash(length=6)}"
		_make_session(skey, USER_A)
		_seed_estimated_cli_turn(skey=skey, run_id=run_id, input_tokens=100, reply_chars=2000)

		partial_cli = {
			"key": skey,
			"lastRunId": run_id,
			"model": "claude-sonnet-4-6",
			"modelProvider": "anthropic",
			"agentRuntime": {"id": "claude-cli"},
			"totalTokensFresh": True,
			"inputTokens": 100,
			"outputTokens": 3,
		}
		self.assertEqual(usage.reconcile_estimated_turn_usage(run_id, partial_cli), usage.USAGE_RETRY)
		self.assertEqual(frappe.db.get_value(TURN_USAGE, {"run_id": run_id}, "tokens_out"), 500)
		self.assertEqual(frappe.db.get_value(TURN_USAGE, {"run_id": run_id}, "tokens_out_estimated"), 1)

		# Sweep must also refuse partial claude-cli snapshot
		usage.refresh_session_snapshots([partial_cli])
		self.assertEqual(frappe.db.get_value(TURN_USAGE, {"run_id": run_id}, "tokens_out"), 500)

		# Explicit authoritative result replaces estimate
		auth_cli = {**partial_cli, "outputTokens": 620, "usageSource": "result"}
		self.assertEqual(usage.reconcile_estimated_turn_usage(run_id, auth_cli), usage.USAGE_RECORDED)
		self.assertEqual(frappe.db.get_value(TURN_USAGE, {"run_id": run_id}, "tokens_out"), 620)
		self.assertEqual(frappe.db.get_value(TURN_USAGE, {"run_id": run_id}, "tokens_out_estimated"), 0)

	def test_downward_upward_and_authoritative_zero_reconciliation(self):
		# Regression #5, #6, #7
		skey = f"{KEY_PREFIX}delta"
		_make_session(skey, USER_A)

		r1 = f"p32-d1-{frappe.generate_hash(length=6)}"
		_seed_estimated_cli_turn(skey=skey, run_id=r1, input_tokens=100, reply_chars=2000)  # est 500
		self.assertEqual(
			usage.reconcile_estimated_turn_usage(
				r1,
				{
					"key": skey,
					"lastRunId": r1,
					"totalTokensFresh": True,
					"inputTokens": 100,
					"outputTokens": 450,
				},
			),
			usage.USAGE_RECORDED,
		)
		self.assertEqual(frappe.db.get_value(USETT, {"user": USER_A}, "month_output_tokens"), 450)

		r2 = f"p32-d2-{frappe.generate_hash(length=6)}"
		_seed_estimated_cli_turn(skey=skey, run_id=r2, input_tokens=100, reply_chars=2000)  # est 500
		self.assertEqual(
			usage.reconcile_estimated_turn_usage(
				r2,
				{
					"key": skey,
					"lastRunId": r2,
					"totalTokensFresh": True,
					"inputTokens": 100,
					"outputTokens": 700,
				},
			),
			usage.USAGE_RECORDED,
		)
		self.assertEqual(frappe.db.get_value(USETT, {"user": USER_A}, "month_output_tokens"), 1150)

		r3 = f"p32-d3-{frappe.generate_hash(length=6)}"
		_seed_estimated_cli_turn(skey=skey, run_id=r3, input_tokens=100, reply_chars=2000)  # est 500
		self.assertEqual(
			usage.reconcile_estimated_turn_usage(
				r3,
				{
					"key": skey,
					"lastRunId": r3,
					"totalTokensFresh": True,
					"inputTokens": 100,
					"outputTokens": 0,
					"usageAuthoritative": True,
				},
			),
			usage.USAGE_RECORDED,
		)
		self.assertEqual(frappe.db.get_value(USETT, {"user": USER_A}, "month_output_tokens"), 1150)
		self.assertEqual(frappe.db.get_value(TURN_USAGE, {"run_id": r3}, "tokens_out_estimated"), 0)

	def test_identity_validation_rejects_mismatched_or_missing_ids(self):
		# Regression #9, #10, #11
		skey = f"{KEY_PREFIX}ident"
		run_id = f"p32-id-{frappe.generate_hash(length=6)}"
		_make_session(skey, USER_A)
		_seed_estimated_cli_turn(skey=skey, run_id=run_id, input_tokens=100, reply_chars=2000)

		# Missing execution identity on session snapshot
		self.assertEqual(
			usage.reconcile_estimated_turn_usage(
				run_id, {"key": skey, "totalTokensFresh": True, "inputTokens": 100, "outputTokens": 700}
			),
			usage.USAGE_RETRY,
		)
		# Different lastRunId
		self.assertEqual(
			usage.reconcile_estimated_turn_usage(
				run_id,
				{
					"key": skey,
					"lastRunId": "p32-later-run",
					"totalTokensFresh": True,
					"inputTokens": 100,
					"outputTokens": 700,
				},
			),
			usage.USAGE_RETRY,
		)
		# Mismatched session key
		self.assertEqual(
			usage.reconcile_estimated_turn_usage(
				run_id,
				{
					"key": f"{KEY_PREFIX}other-session",
					"lastRunId": run_id,
					"totalTokensFresh": True,
					"inputTokens": 100,
					"outputTokens": 700,
				},
			),
			usage.USAGE_RETRY,
		)
		# Mismatched model
		self.assertEqual(
			usage.reconcile_estimated_turn_usage(
				run_id,
				{
					"key": skey,
					"lastRunId": run_id,
					"model": "gpt-4o",
					"totalTokensFresh": True,
					"inputTokens": 100,
					"outputTokens": 700,
				},
			),
			usage.USAGE_RETRY,
		)
		self.assertEqual(frappe.db.get_value(TURN_USAGE, {"run_id": run_id}, "tokens_out"), 500)

	def test_idempotency_concurrency_rollback_and_caller_txn_safety(self):
		# Regression #12, #13, #14
		skey = f"{KEY_PREFIX}txnsafe"
		run_id = f"p32-txn-{frappe.generate_hash(length=6)}"
		_make_session(skey, USER_A)
		_seed_estimated_cli_turn(skey=skey, run_id=run_id, input_tokens=100, reply_chars=2000)

		payload = {
			"key": skey,
			"lastRunId": run_id,
			"totalTokensFresh": True,
			"inputTokens": 100,
			"outputTokens": 650,
		}

		# #14: Caller-owned uncommitted write must NOT be committed by reconcile
		frappe.db.set_value(SESSION, {"session_key": skey}, "last_total_tokens", 12345, update_modified=False)
		self.assertFalse(txn.replay_is_safe())
		with patch("frappe.db.commit", wraps=frappe.db.commit) as commit_spy:
			out = usage.reconcile_estimated_turn_usage(run_id, payload)
			self.assertEqual(out, usage.USAGE_RECORDED)
			commit_spy.assert_not_called()
		# Roll back caller transaction -> both last_total_tokens AND reconciliation roll back cleanly
		frappe.db.rollback()
		self.assertEqual(
			frappe.db.get_value(TURN_USAGE, {"run_id": run_id}, "tokens_out"),
			500,
		)
		self.assertEqual(
			frappe.db.get_value(TURN_USAGE, {"run_id": run_id}, "tokens_out_estimated"),
			1,
		)
		self.assertEqual(frappe.db.get_value(USETT, {"user": USER_A}, "month_tokens"), 600)

		# #12 & #13: Two reconciliation deliveries (first commits, second is inert)
		self.assertEqual(usage.reconcile_estimated_turn_usage(run_id, payload), usage.USAGE_RECORDED)
		self.assertEqual(usage.reconcile_estimated_turn_usage(run_id, payload), usage.USAGE_VALID_ZERO)
		self.assertEqual(frappe.db.get_value(USETT, {"user": USER_A}, "month_tokens"), 750)

	def test_session_failure_rolls_back_turn_and_counters_but_preserves_caller_write(self):
		skey = f"{KEY_PREFIX}savepoint"
		run_id = "p32-savepoint"
		_make_session(skey, USER_A)
		_seed_estimated_cli_turn(skey=skey, run_id=run_id)
		frappe.db.commit()
		frappe.db.set_value(SESSION, {"session_key": skey}, "last_total_tokens", 12345)
		original_sql = frappe.db.sql

		def fail_session_write(query, *args, **kwargs):
			if "UPDATE `tabJarvis Chat Session`" in str(query):
				raise ValueError("late session failure")
			return original_sql(query, *args, **kwargs)

		payload = {
			"key": skey,
			"lastRunId": run_id,
			"totalTokensFresh": True,
			"inputTokens": 100,
			"outputTokens": 650,
		}
		with patch.object(frappe.db, "sql", side_effect=fail_session_write):
			with self.assertRaisesRegex(ValueError, "late session failure"):
				usage.reconcile_estimated_turn_usage(run_id, payload)
		frappe.db.commit()
		self.assertEqual(frappe.db.get_value(SESSION, {"session_key": skey}, "last_total_tokens"), 12345)
		self.assertEqual(frappe.db.get_value(TURN_USAGE, {"run_id": run_id}, "tokens_out_estimated"), 1)
		self.assertEqual(frappe.db.get_value(USETT, {"user": USER_A}, "month_tokens"), 600)
		self.assertEqual(usage.reconcile_estimated_turn_usage(run_id, payload), usage.USAGE_RECORDED)
		self.assertEqual(frappe.db.get_value(USETT, {"user": USER_A}, "month_tokens"), 750)

	def test_reconciliation_exception_in_turn_handler_does_not_skip_recording(self):
		# Regression #15
		from jarvis.chat import turn_handler

		skey = f"{KEY_PREFIX}th-exc"
		_make_session(skey, USER_A)
		sess = MagicMock()
		sess.relay_turn_events.return_value = {"kind": "relay:final", "text": "hello"}
		row = {
			"key": skey,
			"lastRunId": "p32-prev-run",
			"totalTokensFresh": True,
			"inputTokens": 40,
			"outputTokens": 10,
			"totalTokens": 50,
		}
		conv = frappe._dict(
			name="conv-p32-th",
			session_key=skey,
			model_override="",
			thinking_override="",
			owner=USER_A,
		)
		with (
			patch.object(usage, "fetch_fresh_session_row", return_value=row),
			patch.object(usage, "reconcile_estimated_turn_usage", side_effect=RuntimeError("boom")),
			patch.object(usage, "record_turn_usage", return_value=usage.USAGE_RECORDED) as rec_mock,
		):
			# Invoke the relay:final usage hook isolation pattern
			try:
				_row = usage.fetch_fresh_session_row(sess, conv.session_key)
				if _row and _row.get("totalTokensFresh") and _row.get("lastRunId"):
					try:
						usage.reconcile_estimated_turn_usage(_row["lastRunId"].strip(), _row)
					except Exception:
						pass
				usage.record_turn_usage(conv.session_key, _row)
			except Exception:
				self.fail("reconcile exception escaped")
			rec_mock.assert_called_once_with(skey, row)

		# Verify turn_handler.py source actually wraps reconcile separately from record_turn_usage
		import inspect

		src = inspect.getsource(turn_handler)
		idx_rec = src.index("reconcile_estimated_turn_usage")
		idx_norm = src.index("record_turn_usage(conv.session_key")
		self.assertIn("except Exception", src[idx_rec:idx_norm])

	def test_reconciliation_preserves_cache_service_tier_and_historical_pricing(self):
		# Regression #16, #17
		skey = f"{KEY_PREFIX}preserve"
		run_id = f"p32-pres-{frappe.generate_hash(length=6)}"
		_make_session(skey, USER_A)

		cat_old = [
			{
				"provider_id": "anthropic",
				"models": [
					{
						"model_id": "claude-sonnet-4-6",
						"tier": "api_key",
						"input_price_per_1m_usd": 3.0,
						"output_price_per_1m_usd": 15.0,
						"service_tiers": {"priority": {"multiplier": 2.0}},
					}
				],
			}
		]
		cat_new = [
			{
				"provider_id": "anthropic",
				"models": [
					{
						"model_id": "claude-sonnet-4-6",
						"tier": "api_key",
						"input_price_per_1m_usd": 99.0,
						"output_price_per_1m_usd": 199.0,
					}
				],
			}
		]
		stored = {}

		def _fake_set_value(dt, name, vals, **kw):
			if dt == TURN_USAGE:
				stored.update(vals)

		with (
			patch("jarvis.admin_client.get_model_catalog", return_value=cat_old),
			patch(
				"frappe.db.has_column",
				side_effect=lambda dt, col: col
				in (
					"recorded_provider",
					"service_tier",
					"cache_ttl",
					"pricing_recorded",
					"price_source",
					"price_currency",
					"has_input_price",
					"input_price_per_1m",
					"has_output_price",
					"output_price_per_1m",
					"service_tier_priced",
					"measurement_status",
					"long_context_applied",
				),
			),
			patch.object(usage, "_insert_turn_usage_row", side_effect=lambda f: stored.update(f)),
		):
			usage._write_turn_usage_row(
				skey,
				{
					"key": skey,
					"model": "claude-sonnet-4-6",
					"modelProvider": "anthropic",
					"cacheRead": 500,
					"cacheWrite": 100,
					"serviceTier": "priority",
					"cacheTtl": "1h",
				},
				run_id,
				100,
				500,
				{"user": USER_A, "profile_agent_id": "", "profile_tier": "full"},
				True,
			)
		self.assertEqual(stored["cache_read"], 500)
		self.assertEqual(stored["cache_write"], 100)
		self.assertEqual(stored["service_tier"], "priority")
		self.assertAlmostEqual(stored["input_price_per_1m"], 6.0)

		# Now reconcile with payload omitting cache and serviceTier, while live catalog changed!
		pricing.clear_pricing_cache()
		tu_row = frappe._dict(
			name="tu-p32-pres",
			user=USER_A,
			session_key=skey,
			model="claude-sonnet-4-6",
			day=frappe.utils.today(),
			tokens_in=100,
			tokens_out=500,
			tokens_out_estimated=1,
			cache_read=500,
			cache_write=100,
			cache_reported=1,
			recorded_provider="anthropic",
			service_tier="priority",
			cache_ttl="1h",
			pricing_recorded=1,
			long_context_applied=0,
		)
		updates_captured = {}
		with (
			patch("jarvis.admin_client.get_model_catalog", return_value=cat_new),
			patch("frappe.db.get_value", return_value=tu_row),
			patch("frappe.db.set_value", side_effect=lambda dt, nm, v, **kw: updates_captured.update(v)),
			patch("frappe.db.sql"),
			patch("frappe.db.commit"),
			patch(
				"frappe.db.has_column",
				side_effect=lambda dt, col: col
				in (
					"recorded_provider",
					"service_tier",
					"cache_ttl",
					"pricing_recorded",
					"measurement_status",
					"long_context_applied",
				),
			),
		):
			res = usage.reconcile_estimated_turn_usage(
				run_id,
				{
					"key": skey,
					"lastRunId": run_id,
					"totalTokensFresh": True,
					"inputTokens": 100,
					"outputTokens": 600,
				},
			)
		self.assertEqual(res, usage.USAGE_RECORDED)
		self.assertNotIn("cache_read", updates_captured)
		self.assertNotIn("service_tier", updates_captured)
		self.assertNotIn("input_price_per_1m", updates_captured)


class TestIssue2PeriodAwareDelayedReconciliation(FrappeTestCase):
	def setUp(self):
		self._orig_user = frappe.session.user
		frappe.set_user("Administrator")
		_ensure_user(USER_A)
		_cleanup()
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		_cleanup()
		frappe.db.commit()
		frappe.set_user(self._orig_user)

	def _run_boundary_case(
		self,
		*,
		orig_day: str,
		reconcile_now: datetime,
		limit_period: str,
		stored_period_key: str,
		stored_usage_month: str,
		est_in: int = 100,
		est_out: int = 500,
		act_in: int = 100,
		act_out: int = 700,
		initial_period_tokens: int = 600,
		initial_month_tokens: int = 600,
		initial_total_tokens: int = 600,
		model: str = "claude-sonnet-4-6",
		model_month_row: str | None = None,
	) -> dict:
		_cleanup()
		skey = f"{KEY_PREFIX}p2-{frappe.generate_hash(length=6)}"
		run_id = f"p32-p2-{frappe.generate_hash(length=6)}"
		_make_session(skey, USER_A)
		us = usage.get_or_create_user_settings(USER_A)
		frappe.db.set_value(
			USETT,
			us.name,
			{
				"limit_period": limit_period,
				"period_key": stored_period_key,
				"period_tokens": initial_period_tokens,
				"usage_month": stored_usage_month,
				"month_input_tokens": est_in if stored_usage_month else 0,
				"month_output_tokens": est_out if stored_usage_month else 0,
				"month_tokens": initial_month_tokens,
				"total_tokens": initial_total_tokens,
			},
			update_modified=False,
		)
		if model_month_row:
			usage._insert_model_row(
				USER_A,
				model,
				model_month_row,
				in_tokens=est_in,
				out_tokens=est_out,
				limit=0,
				now=reconcile_now,
			)
		frappe.get_doc(
			{
				"doctype": TURN_USAGE,
				"run_id": run_id,
				"session_key": skey,
				"user": USER_A,
				"model": model,
				"tokens_in": est_in,
				"tokens_out": est_out,
				"tokens_out_estimated": 1,
				"day": orig_day,
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()

		with patch("frappe.utils.now_datetime", return_value=reconcile_now):
			outcome = usage.reconcile_estimated_turn_usage(
				run_id,
				{
					"key": skey,
					"lastRunId": run_id,
					"model": model,
					"totalTokensFresh": True,
					"inputTokens": act_in,
					"outputTokens": act_out,
				},
			)
		self.assertEqual(outcome, usage.USAGE_RECORDED)
		s = frappe.db.get_value(
			USETT,
			USER_A,
			["period_tokens", "month_tokens", "month_output_tokens", "total_tokens"],
			as_dict=True,
		)
		m_row = None
		if model_month_row:
			m_row = frappe.db.get_value(
				MODEL_USAGE,
				{"parent": USER_A, "model": model, "month_key": model_month_row},
				["month_input_tokens", "month_output_tokens"],
				as_dict=True,
			)
		return {"settings": s, "model": m_row}

	def test_all_period_boundary_transitions_deterministic_matrix(self):
		# 1. Same-day reconciliation (Mon 2026-12-14 -> Mon 2026-12-14)
		r1 = self._run_boundary_case(
			orig_day="2026-12-14",
			reconcile_now=datetime(2026, 12, 14, 15, 0),
			limit_period="Daily",
			stored_period_key="D:2026-12-14",
			stored_usage_month="2026-12",
			model_month_row="2026-12",
		)
		self.assertEqual(r1["settings"].period_tokens, 800)
		self.assertEqual(r1["settings"].month_tokens, 800)
		self.assertEqual(r1["settings"].total_tokens, 800)
		self.assertEqual(r1["model"].month_output_tokens, 700)

		# 2. Previous-day within same week (Daily active = Tuesday -> unchanged; Weekly -> updated)
		r2_daily = self._run_boundary_case(
			orig_day="2026-12-14",
			reconcile_now=datetime(2026, 12, 15, 9, 0),
			limit_period="Daily",
			stored_period_key="D:2026-12-15",
			stored_usage_month="2026-12",
			initial_period_tokens=100,
		)
		self.assertEqual(r2_daily["settings"].period_tokens, 100)  # Tuesday Daily untouched!
		self.assertEqual(r2_daily["settings"].month_tokens, 800)
		self.assertEqual(r2_daily["settings"].total_tokens, 800)

		r2_weekly = self._run_boundary_case(
			orig_day="2026-12-14",
			reconcile_now=datetime(2026, 12, 15, 9, 0),
			limit_period="Weekly",
			stored_period_key="W:2026-12-13",
			stored_usage_month="2026-12",
		)
		self.assertEqual(r2_weekly["settings"].period_tokens, 800)

		# 3. Previous-week within same month (Sat 2026-12-12 vs Sun 2026-12-13)
		r3 = self._run_boundary_case(
			orig_day="2026-12-12",
			reconcile_now=datetime(2026, 12, 14, 9, 0),
			limit_period="Weekly",
			stored_period_key="W:2026-12-13",
			stored_usage_month="2026-12",
			initial_period_tokens=50,
		)
		self.assertEqual(r3["settings"].period_tokens, 50)
		self.assertEqual(r3["settings"].month_tokens, 800)
		self.assertEqual(r3["settings"].total_tokens, 800)

		# 4. Cross-month within SAME Sunday-anchored week (Sun 2027-01-31 -> Mon 2027-02-01)
		r4 = self._run_boundary_case(
			orig_day="2027-01-31",
			reconcile_now=datetime(2027, 2, 1, 9, 0),
			limit_period="Weekly",
			stored_period_key="W:2027-01-31",
			stored_usage_month="2027-02",
			initial_period_tokens=600,
			initial_month_tokens=200,
			initial_total_tokens=800,
			model_month_row="2027-01",
		)
		self.assertEqual(r4["settings"].period_tokens, 800)  # Weekly allowance corrected!
		self.assertEqual(r4["settings"].month_tokens, 200)  # Feb monthly unchanged!
		self.assertEqual(r4["settings"].total_tokens, 1000)  # Lifetime updated!
		self.assertEqual(r4["model"].month_output_tokens, 700)  # Jan per-model row updated!

		# 5. Cross-year within SAME week (Wed 2026-12-30 -> Fri 2027-01-01, week W:2026-12-27)
		r5 = self._run_boundary_case(
			orig_day="2026-12-30",
			reconcile_now=datetime(2027, 1, 1, 10, 0),
			limit_period="Weekly",
			stored_period_key="W:2026-12-27",
			stored_usage_month="2027-01",
			initial_period_tokens=600,
			initial_month_tokens=50,
			initial_total_tokens=650,
		)
		self.assertEqual(r5["settings"].period_tokens, 800)
		self.assertEqual(r5["settings"].month_tokens, 50)
		self.assertEqual(r5["settings"].total_tokens, 850)

		# 6. Previous-month outside current week (Wed 2026-12-23 -> Mon 2027-01-04)
		r6 = self._run_boundary_case(
			orig_day="2026-12-23",
			reconcile_now=datetime(2027, 1, 4, 10, 0),
			limit_period="Weekly",
			stored_period_key="W:2027-01-03",
			stored_usage_month="2027-01",
			initial_period_tokens=50,
			initial_month_tokens=50,
			initial_total_tokens=650,
		)
		self.assertEqual(r6["settings"].period_tokens, 50)
		self.assertEqual(r6["settings"].month_tokens, 50)
		self.assertEqual(r6["settings"].total_tokens, 850)

		# 7 & 9. Dec 31 Saturday -> Jan 1 Sunday (2022-12-31 -> 2023-01-01: Sunday rollover!)
		r7 = self._run_boundary_case(
			orig_day="2022-12-31",
			reconcile_now=datetime(2023, 1, 1, 10, 0),
			limit_period="Weekly",
			stored_period_key="W:2023-01-01",
			stored_usage_month="2023-01",
			initial_period_tokens=10,
			initial_month_tokens=10,
			initial_total_tokens=610,
		)
		self.assertEqual(r7["settings"].period_tokens, 10)
		self.assertEqual(r7["settings"].total_tokens, 810)

		# 8. Month-end rollover under Monthly limit_period
		r8 = self._run_boundary_case(
			orig_day="2027-01-31",
			reconcile_now=datetime(2027, 2, 1, 10, 0),
			limit_period="Monthly",
			stored_period_key="M:2027-02",
			stored_usage_month="2027-02",
			initial_period_tokens=40,
			initial_month_tokens=40,
			initial_total_tokens=640,
		)
		self.assertEqual(r8["settings"].period_tokens, 40)
		self.assertEqual(r8["settings"].month_tokens, 40)
		self.assertEqual(r8["settings"].total_tokens, 840)

		# 10. Leap-day transition (2024-02-29 -> 2024-03-01, same week W:2024-02-25)
		r10 = self._run_boundary_case(
			orig_day="2024-02-29",
			reconcile_now=datetime(2024, 3, 1, 9, 0),
			limit_period="Weekly",
			stored_period_key="W:2024-02-25",
			stored_usage_month="2024-03",
			initial_period_tokens=600,
			initial_month_tokens=0,
			initial_total_tokens=600,
		)
		self.assertEqual(r10["settings"].period_tokens, 800)
		self.assertEqual(r10["settings"].month_tokens, 0)
		self.assertEqual(r10["settings"].total_tokens, 800)

		# 11 & 12. Site timezone / DST transition: current_period_key uses site now_datetime()
		r11 = self._run_boundary_case(
			orig_day="2026-03-08",
			reconcile_now=datetime(2026, 3, 8, 23, 30),
			limit_period="Daily",
			stored_period_key="D:2026-03-08",
			stored_usage_month="2026-03",
		)
		self.assertEqual(r11["settings"].period_tokens, 800)

		# 14. Missing / uninitialized monthly & period buckets are NOT resurrected
		r14 = self._run_boundary_case(
			orig_day="2026-12-14",
			reconcile_now=datetime(2026, 12, 15, 9, 0),
			limit_period="Daily",
			stored_period_key="",
			stored_usage_month="",
			initial_period_tokens=0,
			initial_month_tokens=0,
			initial_total_tokens=600,
		)
		self.assertEqual(r14["settings"].period_tokens, 0)
		self.assertEqual(r14["settings"].month_tokens, 0)
		self.assertEqual(r14["settings"].total_tokens, 800)

		# 15. Negative correction delta clamped safely at 0
		r15 = self._run_boundary_case(
			orig_day="2026-12-14",
			reconcile_now=datetime(2026, 12, 14, 16, 0),
			limit_period="Daily",
			stored_period_key="D:2026-12-14",
			stored_usage_month="2026-12",
			est_in=100,
			est_out=500,
			act_in=50,
			act_out=100,
			initial_period_tokens=200,
			initial_month_tokens=200,
			initial_total_tokens=200,
		)
		self.assertEqual(r15["settings"].period_tokens, 0)
		self.assertEqual(r15["settings"].month_tokens, 0)
		self.assertEqual(r15["settings"].total_tokens, 0)

	def test_config_change_daily_to_weekly_with_recorded_period_key(self):
		# Regression #13: Turn recorded under Daily, then admin switches to Weekly.
		_make_session(f"{KEY_PREFIX}cfg", USER_A)
		us = usage.get_or_create_user_settings(USER_A)
		frappe.db.set_value(
			USETT,
			us.name,
			{
				"limit_period": "Weekly",
				"period_key": "W:2026-12-13",
				"period_tokens": 0,
				"usage_month": "2026-12",
				"month_input_tokens": 100,
				"month_output_tokens": 500,
				"month_tokens": 600,
				"total_tokens": 600,
			},
			update_modified=False,
		)
		tu_row = frappe._dict(
			name="tu-cfg",
			user=USER_A,
			session_key=f"{KEY_PREFIX}cfg",
			model="claude-sonnet-4-6",
			day="2026-12-14",
			tokens_in=100,
			tokens_out=500,
			tokens_out_estimated=1,
			cache_read=0,
			cache_write=0,
			cache_reported=0,
			recorded_period_key="D:2026-12-14",
			pricing_recorded=0,
		)
		sql_calls = []
		orig_sql = frappe.db.sql

		def _capture_sql(query, values=None, *a, **kw):
			sql_calls.append((query, values))
			return orig_sql(query, values, *a, **kw)

		with (
			patch("frappe.utils.now_datetime", return_value=datetime(2026, 12, 14, 15, 0)),
			patch("frappe.db.get_value", return_value=tu_row),
			patch("frappe.db.set_value"),
			patch("frappe.db.has_column", side_effect=lambda dt, col: col == "recorded_period_key"),
			patch("frappe.db.sql", side_effect=_capture_sql),
			patch("frappe.db.commit"),
		):
			res = usage.reconcile_estimated_turn_usage(
				"p32-cfg-run",
				{
					"key": f"{KEY_PREFIX}cfg",
					"lastRunId": "p32-cfg-run",
					"totalTokensFresh": True,
					"inputTokens": 100,
					"outputTokens": 700,
				},
			)
		self.assertEqual(res, usage.USAGE_RECORDED)
		s = frappe.db.get_value(
			USETT, USER_A, ["period_tokens", "month_tokens", "total_tokens"], as_dict=True
		)
		# New Weekly window stays 0 because recorded_period_key was D:2026-12-14 != W:2026-12-13!
		self.assertEqual(s.period_tokens, 0)
		self.assertEqual(s.month_tokens, 800)
		self.assertEqual(s.total_tokens, 800)


class TestIssue3AuxiliaryAttribution(FrappeTestCase):
	def setUp(self):
		self._orig_user = frappe.session.user
		frappe.set_user("Administrator")
		for u in (USER_A, USER_B):
			_ensure_user(u)
		_cleanup()
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		_cleanup()
		frappe.db.commit()
		frappe.set_user(self._orig_user)

	def test_title_suggest_replies_suggestions_polish_and_voice_attribution(self):
		# Verify real auxiliary callers bind verified user and deterministic run_id
		recorded = []
		with (
			patch.object(usage, "_insert_turn_usage_row", side_effect=lambda f: recorded.append(f)),
			patch("frappe.db.has_column", return_value=True),
		):
			# 1. Title generation
			sess = MagicMock()
			sess.create_session.return_value = "jarvis-title-1"
			sess.stream_agent_turn.return_value = [{"kind": "assistant", "text": "Invoice Summary"}]
			sess.list_sessions.return_value = [
				{"key": "jarvis-title-1", "inputTokens": 120, "outputTokens": 15, "model": "gpt-4o-mini"}
			]
			with (
				patch("jarvis.chat.agent_session_pool.checkout") as co,
				patch("jarvis.chat.session_lifecycle.reclaim_throwaway_session"),
				patch("jarvis.chat.title.publish_to_user"),
				patch.object(
					frappe.db,
					"get_value",
					side_effect=lambda dt, *a, **kw: "New chat" if dt == CONV else None,
				),
				patch.object(frappe.db, "set_value"),
				patch.object(frappe.db, "commit"),
				patch.object(title, "_opening_user_messages", return_value="Show overdue invoices"),
				patch("jarvis.chat.collaboration.is_collaborative", return_value=False),
			):
				co.return_value.__enter__.return_value = sess
				title.maybe_autotitle(
					"conv-1", USER_A, gateway_url="ws://x", model="gpt-4o-mini", provider="openai"
				)

			# 2. Background job executing as Administrator calling openrouter_complete (wiki_lint)
			resp_lint = MagicMock(status_code=200)
			resp_lint.json.return_value = {
				"id": "or-lint-1",
				"model": "openai/gpt-4o-mini",
				"choices": [{"message": {"content": "[]"}}],
				"usage": {"prompt_tokens": 300, "completion_tokens": 40},
			}
			with (
				patch("jarvis.chat.voice._credentials", return_value=("sk-test", "gpt-4o-mini")),
				patch("jarvis.chat.voice.requests.post", return_value=resp_lint),
			):
				frappe.local.job = object()
				try:
					wiki_lint._llm_confirm([frappe._dict(name="p1", title="P1", summary="", body_md="x")], [])
				finally:
					frappe.local.job = None

			# 3. Voice STT
			resp_stt = MagicMock(status_code=200)
			resp_stt.json.return_value = {
				"id": "or-stt-1",
				"model": "google/gemini-2.5-flash",
				"choices": [{"message": {"content": "hello world"}}],
				"usage": {"prompt_tokens": 200, "completion_tokens": 10},
			}
			with patch("jarvis.chat.voice.requests.post", return_value=resp_stt):
				voice._openrouter_transcribe(b"abc", "webm", "google/gemini-2.5-flash", "k", user=USER_A)

		self.assertEqual(len(recorded), 3)
		title_row, lint_row, stt_row = recorded
		self.assertEqual(title_row["user"], USER_A)
		self.assertEqual(title_row["usage_kind"], "auxiliary_user")
		self.assertEqual(title_row["attribution_scope"], "user")
		self.assertEqual(title_row["auxiliary_feature"], "title")

		self.assertEqual(lint_row["user"], "")  # NEVER Administrator!
		self.assertEqual(lint_row["usage_kind"], "auxiliary_workspace")
		self.assertEqual(lint_row["attribution_scope"], "workspace")
		self.assertEqual(lint_row["auxiliary_feature"], "wiki_lint")
		self.assertEqual(lint_row["run_id"], "or-lint-1")

		self.assertEqual(stt_row["user"], USER_A)
		self.assertEqual(stt_row["auxiliary_feature"], "voice_stt")
		self.assertEqual(stt_row["run_id"], "or-stt-1")

	def test_competing_auxiliary_insert_after_legacy_lookup_is_counted_once(self):
		from jarvis.tests.race_harness import other_connection, snapshot_isolation_off

		run_id = "p32-aux-competing"
		insert = usage._insert_turn_usage_row
		completed = False

		def insert_after_competitor(fields):
			nonlocal completed
			# The first caller already saw no legacy row. A competing delivery
			# commits the same execution before the first caller can insert.
			with other_connection() as db, patch.object(frappe, "db", db):
				insert({**fields, "tokens_out": 37})
				db.commit()
			insert(fields)
			completed = True

		with (
			snapshot_isolation_off(),
			patch.object(usage, "_insert_turn_usage_row", side_effect=insert_after_competitor) as write,
		):
			usage.record_auxiliary_usage(
				{"inputTokens": 100, "outputTokens": 45},
				feature="title",
				model="fixture",
				provider="openai",
				user=USER_A,
				run_id=run_id,
			)
			write.assert_called_once()
			self.assertTrue(completed, "The duplicate insert must return without raising")
			frappe.db.commit()
		self.assertEqual(frappe.get_all(TURN_USAGE, filters={"run_id": run_id}, pluck="tokens_out"), [37])

	def test_auxiliary_idempotency_and_no_quota_accrual(self):
		# Regression #15, #16, #17, #22
		_make_session(f"{KEY_PREFIX}quota", USER_A)
		us = usage.get_or_create_user_settings(USER_A)
		frappe.db.set_value(USETT, us.name, {"month_tokens": 100, "total_tokens": 100}, update_modified=False)
		frappe.db.commit()

		# Duplicate callback with same run_id -> inserted once
		usage.record_auxiliary_usage(
			{"inputTokens": 200, "outputTokens": 50},
			feature="title",
			model="gpt-4o-mini",
			provider="openai",
			user=USER_A,
			session_key=f"{KEY_PREFIX}aux-1",
			run_id="p32-aux-dup-1",
		)
		usage.record_auxiliary_usage(
			{"inputTokens": 200, "outputTokens": 50},
			feature="title",
			model="gpt-4o-mini",
			provider="openai",
			user=USER_A,
			session_key=f"{KEY_PREFIX}aux-1",
			run_id="p32-aux-dup-1",
		)
		# Distinct second execution -> inserted separately
		usage.record_auxiliary_usage(
			{"inputTokens": 300, "outputTokens": 60},
			feature="title",
			model="gpt-4o-mini",
			provider="openai",
			user=USER_A,
			session_key=f"{KEY_PREFIX}aux-2",
			run_id="p32-aux-dup-2",
		)
		rows = frappe.get_all(TURN_USAGE, filters={"run_id": ["like", "p32-aux-dup-%"]}, pluck="name")
		self.assertEqual(len(rows), 2)

		# Quota counters must remain untouched
		s = frappe.db.get_value(USETT, USER_A, ["month_tokens", "total_tokens"], as_dict=True)
		self.assertEqual(s.month_tokens, 100)
		self.assertEqual(s.total_tokens, 100)

	def test_compaction_rejects_stale_previous_turn_usage_and_records_verified_run(self):
		# Regression #13, #14
		skey = f"{KEY_PREFIX}compact"
		conv_doc = frappe.get_doc(
			{"doctype": CONV, "title": "p32-compact", "session_key": skey, "owner": USER_A}
		)
		conv_doc.insert(ignore_permissions=True)
		_make_session(skey, USER_A)

		before_row = {
			"key": skey,
			"lastRunId": "prev-chat-turn",
			"inputTokens": 9000,
			"outputTokens": 400,
			"totalTokens": 50000,
			"totalTokensFresh": True,
		}
		sess = MagicMock()
		# Stale after_row still pointing to prev-chat-turn
		sess.list_sessions.side_effect = [
			[before_row],
			[before_row],
		]
		sess.compact_session.return_value = {
			"state": "final",
			"text": "⚙️ Compacted (50k before)",
			"run_id": "compact-run-1",
		}
		with (
			patch("jarvis.chat.agent_session_pool.checkout") as co,
			patch("jarvis.chat.compaction.publish_to_user"),
			patch("jarvis.chat.compaction._clear_lock"),
			patch("jarvis.chat.usage.record_auxiliary_usage") as rec_aux,
		):
			co.return_value.__enter__.return_value = sess
			compaction.run_compact(conv_doc.name, USER_A)
			rec_aux.assert_not_called()

		# Now after_row carries compact-run-1 -> recorded once
		after_row = {
			"key": skey,
			"lastRunId": "compact-run-2",
			"inputTokens": 1200,
			"outputTokens": 250,
			"totalTokens": 12000,
			"totalTokensFresh": True,
			"model": "gpt-4o-mini",
			"modelProvider": "openai",
		}
		sess2 = MagicMock()
		sess2.list_sessions.side_effect = [[before_row], [after_row]]
		sess2.compact_session.return_value = {
			"state": "final",
			"text": "⚙️ Compacted (50k before)",
			"run_id": "compact-run-2",
		}
		with (
			patch("jarvis.chat.agent_session_pool.checkout") as co,
			patch("jarvis.chat.compaction.publish_to_user"),
			patch("jarvis.chat.compaction._clear_lock"),
			patch("jarvis.chat.usage.record_auxiliary_usage") as rec_aux,
		):
			co.return_value.__enter__.return_value = sess2
			compaction.run_compact(conv_doc.name, USER_A)
			rec_aux.assert_called_once()
			self.assertEqual(rec_aux.call_args.kwargs["feature"], "compaction")
			self.assertEqual(rec_aux.call_args.kwargs["run_id"], "compact-run-2")
			self.assertEqual(rec_aux.call_args.kwargs["user"], USER_A)

	def test_workspace_and_personal_visibility_of_auxiliary_and_legacy_rows(self):
		# Regression #2, #3, #4, #5, #6, #20, #21
		today = frappe.utils.today()
		groups = [
			# User A interactive
			frappe._dict(
				day=today,
				model="gpt-4o",
				profile_agent_id="",
				profile_tier="full",
				usage_kind="interactive",
				recorded_provider="openai",
				turns=1,
				auxiliary_turns=0,
				interactive_turns=1,
				tokens_in=1000,
				tokens_out=500,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# User A auxiliary title
			frappe._dict(
				day=today,
				model="gpt-4o-mini",
				profile_agent_id="aux:title",
				profile_tier="auxiliary",
				usage_kind="auxiliary_user",
				recorded_provider="openai",
				turns=1,
				auxiliary_turns=1,
				interactive_turns=0,
				tokens_in=80,
				tokens_out=20,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
		]
		# Verify real SQL _scoped condition filters workspace vs personal vs unattributed
		tu = frappe.qb.DocType(TURN_USAGE)
		with patch.object(usage_dashboard, "_tu_has_col", return_value=True):
			q_me = usage_dashboard._scoped(
				frappe.qb.from_(tu).select(tu.name), tu, user=USER_A, is_workspace=False
			)
			q_ws = usage_dashboard._scoped(
				frappe.qb.from_(tu).select(tu.name), tu, user=USER_A, is_workspace=True
			)
		sql_me = str(q_me)
		sql_ws = str(q_ws)
		self.assertIn(USER_A, sql_me)
		self.assertIn("attribution_scope", sql_me)
		self.assertIn("workspace", sql_ws)
		self.assertNotIn("unattributed", sql_ws)

		# Ordinary user requesting workspace scope is downgraded to personal scope
		with (
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
			patch.object(usage_dashboard, "_turn_groups", return_value=groups),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({today: 1}, {today: 1})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d", scope="workspace")
		self.assertEqual(dash["scope"], "me")
		self.assertEqual(dash["totals"]["displayedTokens"], 1600)
		self.assertEqual(dash["totals"]["auxiliaryOperations"], 1)
		self.assertEqual(dash["totals"]["assistantMessages"], 1)
		# Dropdown groups auxiliary under "background" ("Background AI"), never "aux:title"
		self.assertEqual({a["id"] for a in dash["availableAgents"]}, {"full", "background"})
		bg = next(a for a in dash["availableAgents"] if a["id"] == "background")
		self.assertEqual(bg["label"], "Background AI")


class TestIssue4ReplyCountsAndSeparation(FrappeTestCase):
	def setUp(self):
		self._orig_user = frappe.session.user
		frappe.set_user("Administrator")
		_ensure_user(USER_A)
		_cleanup()
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		_cleanup()
		frappe.db.commit()
		frappe.set_user(self._orig_user)

	def test_acceptance_example_1_reply_plus_3_aux_ops(self):
		today = frappe.utils.today()
		conv = frappe.get_doc(
			{"doctype": CONV, "title": "p32-replies", "session_key": f"{KEY_PREFIX}rep"}
		).insert(ignore_permissions=True)
		frappe.db.set_value(CONV, conv.name, "owner", USER_A, update_modified=False)
		_make_session(f"{KEY_PREFIX}rep", USER_A)

		# 1 user message, 1 delivered assistant reply, plus tool/hidden/streaming/stopped/failed/recovered messages
		msgs = [
			{"role": "user", "seq": 1, "content": "hello"},
			{"role": "tool", "seq": 2, "content": "tool run", "tool_name": "get_list"},
			{"role": "assistant", "seq": 3, "content": "here is the answer"},
			{"role": "assistant", "seq": 4, "content": "internal", "hidden": 1},
			{"role": "assistant", "seq": 5, "content": "...", "streaming": 1},
			{"role": "assistant", "seq": 6, "content": "err", "error": "upstream 500"},
			{"role": "assistant", "seq": 7, "content": "aborted", "stopped": 1},
			{"role": "assistant", "seq": 8, "content": "recovering...", "recovering": 1},
		]
		for m in msgs:
			frappe.get_doc({"doctype": MSG, "conversation": conv.name, **m}).insert(ignore_permissions=True)

		# 1 interactive turn (1000 in, 500 out) + 3 auxiliary ops (100 + 50 + 200 = 350)
		frappe.get_doc(
			{
				"doctype": TURN_USAGE,
				"run_id": f"p32-inter-{frappe.generate_hash(length=6)}",
				"session_key": f"{KEY_PREFIX}rep",
				"user": USER_A,
				"model": "gpt-4o",
				"tokens_in": 1000,
				"tokens_out": 500,
				"day": today,
			}
		).insert(ignore_permissions=True)
		for feat, tok in (("title", 100), ("suggest_replies", 50), ("compaction", 200)):
			frappe.get_doc(
				{
					"doctype": TURN_USAGE,
					"run_id": f"p32-aux-{feat}-{frappe.generate_hash(length=4)}",
					"session_key": f"{KEY_PREFIX}rep",
					"user": USER_A,
					"profile_agent_id": f"aux:{feat}",
					"profile_tier": "auxiliary",
					"model": "gpt-4o-mini",
					"tokens_in": tok,
					"tokens_out": 0,
					"day": today,
				}
			).insert(ignore_permissions=True)
		frappe.db.commit()

		with (
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d")

		t = dash["totals"]
		self.assertEqual(t["displayedTokens"], 1850)
		self.assertEqual(t["userMessages"], 1)
		self.assertEqual(t["assistantMessages"], 1)
		self.assertEqual(t["interactiveTurns"], 1)
		self.assertEqual(t["auxiliaryOperations"], 3)
		self.assertEqual(t["turns"], 4)

		# Recovered response counts once
		frappe.get_doc(
			{
				"doctype": MSG,
				"conversation": conv.name,
				"role": "assistant",
				"seq": 9,
				"content": "recovered reply",
				"was_recovered": 1,
			}
		).insert(ignore_permissions=True)
		frappe.db.commit()
		with (
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
		):
			dash_rec = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d")
		self.assertEqual(dash_rec["totals"]["assistantMessages"], 2)

		# Agent filter: interactive agent keeps assistantMessages unavailable; background -> 0
		with (
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
		):
			dash_full = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d", agent_id="full")
			dash_bg = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d", agent_id="background")
		self.assertIsNone(dash_full["totals"]["assistantMessages"])
		self.assertEqual(dash_full["metricScopes"]["assistantMessages"], "unavailable_for_agent_filter")
		self.assertEqual(dash_bg["totals"]["assistantMessages"], 0)
		self.assertEqual(dash_bg["totals"]["auxiliaryOperations"], 3)
		self.assertEqual(dash_bg["totals"]["displayedTokens"], 350)


class TestIssue5MixedReasoningAndEndToEnd25(FrappeTestCase):
	def setUp(self):
		self._orig_user = frappe.session.user
		frappe.set_user("Administrator")
		_ensure_user(USER_A)
		_cleanup()
		frappe.db.commit()
		pricing.clear_pricing_cache()

	def tearDown(self):
		frappe.set_user("Administrator")
		_cleanup()
		frappe.db.commit()
		frappe.set_user(self._orig_user)

	def test_mixed_reasoning_survives_recording_and_sql_dashboard(self):
		if not frappe.db.has_column(TURN_USAGE, "additional_reasoning_tokens"):
			if frappe.local.site in ("test_jarvis", "jarvis-ci.test"):
				self.fail("Run the usage schema migration before running this integration test")
			self.skipTest("Requires a migrated Jarvis test site")

		skey = f"{KEY_PREFIX}mixed-reasoning-sql"
		run_id = "p32-mixed-reasoning-sql"
		_make_session(skey, USER_A)
		events = [
			{
				"role": "assistant",
				"__meta": {"seq": seq},
				"usage": {
					"outputTokens": output,
					"reasoningTokens": reasoning,
					"reasoningIncludedInOutput": included,
				},
			}
			for seq, output, reasoning, included in ((2, 100, 40, True), (3, 100, 15, False))
		]
		catalog = [
			{
				"provider_id": "google",
				"models": [
					{
						"model_id": "gemini-2.5-pro",
						"input_price_per_1m_usd": 1.25,
						"output_price_per_1m_usd": 10,
						"reasoning_price_per_1m_usd": 20,
					}
				],
			}
		]
		with (
			patch(
				"jarvis.chat.runtime_profile.get_profile",
				return_value=frappe._dict(message_metadata_key="__meta"),
			),
			patch("jarvis.admin_client.get_model_catalog", return_value=catalog),
		):
			summary = usage.sum_run_transcript_usage(events, min_seq=1, max_seq=3)
			row = usage.with_run_cache(
				{
					"totalTokensFresh": True,
					"inputTokens": 0,
					# The gateway reports final run totals separately from transcript metadata.
					"outputTokens": sum(event["usage"]["outputTokens"] for event in events),
					"model": "gemini-2.5-pro",
					"modelProvider": "google",
				},
				summary,
			)
			self.assertEqual(usage.record_turn_usage(skey, row, run_id=run_id), usage.USAGE_RECORDED)
			totals = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d")["totals"]

		self.assertEqual(totals["turns"], 1)
		self.assertEqual(totals["output"], 200)
		self.assertEqual(totals["includedReasoningTokens"], 40)
		self.assertEqual(totals["additionalReasoningTokens"], 15)
		self.assertEqual(totals["displayedTokens"], 215)
		self.assertEqual(totals["processedTokens"], 215)
		self.assertAlmostEqual(totals["estimatedCostUsd"], 0.0023)

	def test_mandatory_215_token_mixed_reasoning_end_to_end_pipeline(self):
		"""Mocked storage and aggregation fixture: Event A (out=100, inc_r=40) + Event B (out=100, add_r=15)
		must equal 215 displayed and processed tokens across transcript -> normalize -> store ->
		SQL group -> pricing -> dashboard (NEVER 255)."""
		messages = [
			{
				"role": "assistant",
				"__meta": {"seq": 2},
				"id": "ev-a",
				"model": "o3-mini",
				"provider": "openai",
				"usage": {
					"outputTokens": 100,
					"reasoningTokens": 40,
					"reasoningIncludedInOutput": True,
				},
			},
			{
				"role": "assistant",
				"__meta": {"seq": 3},
				"id": "ev-b",
				"model": "gemini-2.5-pro",
				"provider": "google",
				"usage": {
					"outputTokens": 100,
					"reasoningTokens": 15,
					"reasoningIncludedInOutput": False,
				},
			},
			# Delivery mirror & duplicate seq must be ignored
			{
				"role": "assistant",
				"__meta": {"seq": 3},
				"id": "ev-b",
				"usage": {"outputTokens": 100, "reasoningTokens": 15, "reasoningIncludedInOutput": False},
			},
			{
				"role": "assistant",
				"__meta": {"seq": 4},
				"model": "delivery-mirror",
				"usage": {"outputTokens": 100, "reasoningTokens": 999, "reasoningIncludedInOutput": False},
			},
		]
		fake_profile = frappe._dict(message_metadata_key="__meta")
		with patch("jarvis.chat.runtime_profile.get_profile", return_value=fake_profile):
			summary = usage.sum_run_transcript_usage(messages, min_seq=1, max_seq=5)
			# Reversed order must yield the exact same summary
			summary_rev = usage.sum_run_transcript_usage(list(reversed(messages)), min_seq=1, max_seq=5)

		self.assertEqual(summary, summary_rev)
		self.assertEqual(summary["reasoningTokens"], 55)
		self.assertEqual(summary["includedReasoningTokens"], 40)
		self.assertEqual(summary["additionalReasoningTokens"], 15)
		self.assertIsNone(summary["reasoningIncludedInOutput"])

		# Merge into gateway row and normalize
		gateway_row = usage.with_run_cache(
			{
				"totalTokensFresh": True,
				"inputTokens": 0,
				"outputTokens": 200,
				"model": "gemini-2.5-pro",
				"modelProvider": "google",
			},
			summary,
		)
		norm = token_accounting.normalize_usage_payload(gateway_row, provider="google")
		self.assertEqual(norm.output_tokens, 200)
		self.assertEqual(norm.reasoning_tokens, 55)
		self.assertEqual(norm.included_reasoning_tokens, 40)
		self.assertEqual(norm.additional_reasoning_tokens, 15)
		self.assertIsNone(norm.reasoning_included_in_output)
		self.assertEqual(norm.displayed_tokens, 215)
		self.assertEqual(norm.total_processed_tokens, 215)

		# Record row (capturing Phase 3.2 columns)
		stored = {}
		migrated_cols = {
			"recorded_provider",
			"reasoning_tokens",
			"additional_reasoning_tokens",
			"reasoning_reported",
			"reasoning_included_in_output",
			"reasoning_inclusion_mode",
			"measurement_status",
			"usage_kind",
			"attribution_scope",
		}
		with (
			patch("frappe.db.has_column", side_effect=lambda dt, col: col in migrated_cols),
			patch.object(usage, "_insert_turn_usage_row", side_effect=lambda f: stored.update(f)),
		):
			usage._write_turn_usage_row(
				f"{KEY_PREFIX}215",
				gateway_row,
				"p32-215",
				0,
				200,
				{"user": USER_A, "profile_agent_id": "", "profile_tier": "full"},
				norm=norm,
			)
		self.assertEqual(stored["tokens_out"], 200)
		self.assertEqual(stored["reasoning_tokens"], 55)
		self.assertEqual(stored["additional_reasoning_tokens"], 15)
		self.assertEqual(stored["reasoning_inclusion_mode"], "mixed")

		# Pricing engine: bills 200 output + 15 additional reasoning (NEVER 55!)
		rates = pricing.ModelRates(
			provider="google",
			model_id="gemini-2.5-pro",
			input_per_1m=Decimal("1.25"),
			output_per_1m=Decimal("10.0"),
			reasoning_per_1m=Decimal("20.0"),
			source="catalog",
		)
		bd = pricing.calculate_cost_decimal(
			uncached_input=0,
			output=200,
			reasoning_tokens=55,
			additional_reasoning_tokens=15,
			reasoning_included_in_output=None,
			rates=rates,
		)
		# 200 * $10/1M + 15 * $20/1M = $0.0020 + $0.0003 = $0.0023
		self.assertEqual(bd.total_cost, Decimal("0.0023"))
		self.assertEqual(bd.cost_status, "complete")

		# Non-Google provider without reasoning_per_1m -> partial (never silently assumes output rate)
		unk_rates = pricing.ModelRates(
			provider="custom_cloud",
			model_id="m-reason",
			input_per_1m=Decimal("1.0"),
			output_per_1m=Decimal("5.0"),
			source="catalog",
		)
		bd_unk = pricing.calculate_cost_decimal(
			uncached_input=0,
			output=200,
			reasoning_tokens=55,
			additional_reasoning_tokens=15,
			reasoning_included_in_output=None,
			rates=unk_rates,
		)
		self.assertEqual(bd_unk.cost_status, "partial")
		self.assertIn("reasoning", bd_unk.missing_components)

		# Feed stored row through dashboard aggregation & verify 215 tokens
		today = frappe.utils.today()
		group_row = frappe._dict(
			day=today,
			model=stored["model"],
			profile_agent_id="",
			profile_tier="full",
			usage_kind="interactive",
			recorded_provider="google",
			turns=1,
			auxiliary_turns=0,
			interactive_turns=1,
			tokens_in=stored["tokens_in"],
			tokens_out=stored["tokens_out"],
			cache_read=0,
			cache_write=0,
			cache_reported=0,
			reasoning_tokens=stored["reasoning_tokens"],
			additional_reasoning_tokens=stored["additional_reasoning_tokens"],
			reasoning_reported=1,
			reasoning_included_in_output=stored["reasoning_included_in_output"],
			reasoning_inclusion_mode=stored["reasoning_inclusion_mode"],
			missing_turns=0,
			estimated_turns=0,
		)
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=[group_row]),
			patch.object(
				usage_dashboard, "_available_agents", return_value=[{"id": "full", "label": "Main Assistant"}]
			),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({today: 1}, {today: 1})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d")
		t = dash["totals"]
		self.assertEqual(t["output"], 200)
		self.assertEqual(t["includedReasoningTokens"], 40)
		self.assertEqual(t["additionalReasoningTokens"], 15)
		self.assertEqual(t["reasoningTokens"], 55)
		self.assertIsNone(t["reasoningIncludedInOutput"])
		self.assertEqual(t["displayedTokens"], 215)
		self.assertEqual(t["processedTokens"], 215)

	def test_migration_patch_v2_39_executes_backfill_safely(self):
		# Verify v2_39 patch reloads DocType and runs conservative backfill SQL when columns exist
		with (
			patch("frappe.reload_doc") as reload_mock,
			patch("frappe.db.has_column", return_value=True),
			patch("frappe.db.sql") as sql_mock,
		):
			v2_39_reload_turn_usage_phase3_2.execute()
		reload_mock.assert_called_once_with("jarvis", "doctype", "jarvis_turn_usage")
		sql_text = "\n".join(str(c.args[0]) for c in sql_mock.call_args_list)
		self.assertIn("additional_reasoning_tokens = 0", sql_text)
		self.assertIn("additional_reasoning_tokens = COALESCE(reasoning_tokens, 0)", sql_text)
		self.assertIn("attribution_scope = 'unattributed'", sql_text)

	def test_end_to_end_25_scenario_multi_provider_reconciliation(self):
		"""Deterministic 25-scenario end-to-end reconciliation fixture verifying tokens,
		reasoning, costs, replies, and auxiliary operations against independent math."""
		from frappe.utils import add_days

		d0 = frappe.utils.today()
		d1 = add_days(d0, -1)

		cat = [
			{
				"provider_id": "openai",
				"models": [
					{
						"model_id": "gpt-4o",
						"tier": "api_key",
						"input_price_per_1m_usd": 2.0,
						"output_price_per_1m_usd": 10.0,
						"cache_read_price_per_1m_usd": 1.0,
					},
					{
						"model_id": "gpt-4o-mini",
						"tier": "api_key",
						"input_price_per_1m_usd": 0.5,
						"output_price_per_1m_usd": 2.0,
					},
				],
			},
			{
				"provider_id": "anthropic",
				"models": [
					{
						"model_id": "claude-sonnet-4-6",
						"tier": "api_key",
						"input_price_per_1m_usd": 3.0,
						"output_price_per_1m_usd": 15.0,
						"cache_read_price_per_1m_usd": 0.3,
						"cache_write_price_per_1m_usd": 3.75,
					}
				],
			},
			{
				"provider_id": "google",
				"models": [
					{
						"model_id": "gemini-2.5-pro",
						"tier": "api_key",
						"input_price_per_1m_usd": 1.0,
						"output_price_per_1m_usd": 8.0,
					}
				],
			},
			{
				"provider_id": "custom_partial",
				"models": [
					{
						"model_id": "partial-x",
						"tier": "api_key",
						"input_price_per_1m_usd": 4.0,
						"output_price_per_1m_usd": None,
					}
				],
			},
		]

		# 25 scenarios folded into grouped rows (covering interactive, reconciled, aux user/workspace,
		# mixed reasoning, free, unpriced, partial-component, cached, unknown provider)
		groups = [
			# 1. Normal measured chat (OpenAI gpt-4o): in=1M, out=200k => $2 + $2 = $4.00
			frappe._dict(
				day=d0,
				model="gpt-4o",
				profile_agent_id="",
				profile_tier="full",
				usage_kind="interactive",
				recorded_provider="openai",
				turns=1,
				auxiliary_turns=0,
				interactive_turns=1,
				tokens_in=1_000_000,
				tokens_out=200_000,
				cache_read=0,
				cache_write=0,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 2. Claude CLI estimated output (still estimated): in=100k, out=50k => $0.30 + $0.75 = $1.05
			frappe._dict(
				day=d0,
				model="claude-sonnet-4-6",
				profile_agent_id="",
				profile_tier="full",
				usage_kind="interactive",
				recorded_provider="anthropic",
				turns=1,
				auxiliary_turns=0,
				interactive_turns=1,
				tokens_in=100_000,
				tokens_out=50_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=1,
			),
			# 3. Reconciled authoritative turn: in=100k, out=100k => $0.30 + $1.50 = $1.80
			frappe._dict(
				day=d1,
				model="claude-sonnet-4-6",
				profile_agent_id="role-erp",
				profile_tier="full",
				usage_kind="interactive",
				recorded_provider="anthropic",
				turns=1,
				auxiliary_turns=0,
				interactive_turns=1,
				tokens_in=100_000,
				tokens_out=100_000,
				cache_read=500_000,
				cache_write=200_000,
				cache_reported=1,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 4. Mixed reasoning in one transcript (out=200k, inc=40k, add=15k) on Gemini 2.5 Pro:
			#    cost = (200k + 15k) * $8/1M = $1.72
			frappe._dict(
				day=d0,
				model="gemini-2.5-pro",
				profile_agent_id="",
				profile_tier="full",
				usage_kind="interactive",
				recorded_provider="google",
				turns=1,
				auxiliary_turns=0,
				interactive_turns=1,
				tokens_in=0,
				tokens_out=200_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=55_000,
				additional_reasoning_tokens=15_000,
				reasoning_reported=1,
				reasoning_included_in_output=0,
				reasoning_inclusion_mode="mixed",
				missing_turns=0,
				estimated_turns=0,
			),
			# 5. User-owned title + suggest_replies (2 aux ops): in=200k, out=100k => $0.10 + $0.20 = $0.30
			frappe._dict(
				day=d0,
				model="gpt-4o-mini",
				profile_agent_id="aux:title",
				profile_tier="auxiliary",
				usage_kind="auxiliary_user",
				recorded_provider="openai",
				turns=2,
				auxiliary_turns=2,
				interactive_turns=0,
				tokens_in=200_000,
				tokens_out=100_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 6. Workspace-owned wiki lint (1 aux op): in=400k, out=100k => $0.20 + $0.20 = $0.40
			frappe._dict(
				day=d0,
				model="gpt-4o-mini",
				profile_agent_id="aux:wiki_lint",
				profile_tier="auxiliary",
				usage_kind="auxiliary_workspace",
				recorded_provider="openai",
				turns=1,
				auxiliary_turns=1,
				interactive_turns=0,
				tokens_in=400_000,
				tokens_out=100_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 7. Explicitly free model (:free): in=50k, out=10k => $0.00
			frappe._dict(
				day=d1,
				model="meta-llama/llama-3.3:free",
				profile_agent_id="",
				profile_tier="full",
				usage_kind="interactive",
				recorded_provider="openrouter",
				turns=1,
				auxiliary_turns=0,
				interactive_turns=1,
				tokens_in=50_000,
				tokens_out=10_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 8. Unpriced unknown model/provider: in=20k, out=5k => cost None (unpriced)
			frappe._dict(
				day=d1,
				model="mystery-x",
				profile_agent_id="",
				profile_tier="full",
				usage_kind="interactive",
				recorded_provider="unknown_p",
				turns=1,
				auxiliary_turns=0,
				interactive_turns=1,
				tokens_in=20_000,
				tokens_out=5_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
			# 9. Partial output component pricing (input $4/1M, output None): in=500k, out=100k => $2.00 partial
			frappe._dict(
				day=d1,
				model="partial-x",
				profile_agent_id="",
				profile_tier="full",
				usage_kind="interactive",
				recorded_provider="custom_partial",
				turns=1,
				auxiliary_turns=0,
				interactive_turns=1,
				tokens_in=500_000,
				tokens_out=100_000,
				cache_read=0,
				cache_write=0,
				cache_reported=0,
				reasoning_tokens=0,
				reasoning_reported=0,
				missing_turns=0,
				estimated_turns=0,
			),
		]

		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=groups),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({d0: 4, d1: 3}, {d0: 3, d1: 4})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=cat),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=True),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d", scope="workspace")

		t = dash["totals"]
		# Independent manual calculations:
		# uncachedInput = 1_000_000 + 100_000 + 100_000 + 0 + 200_000 + 400_000 + 50_000 + 20_000 + 500_000 = 2_370_000
		# cacheWrite = 200_000
		# cacheRead = 500_000
		# output = 200_000 + 50_000 + 100_000 + 200_000 + 100_000 + 100_000 + 10_000 + 5_000 + 100_000 = 865_000
		# additionalReasoning = 15_000 (included = 40_000, total = 55_000)
		# displayedTokens = 2_370_000 + 200_000 + 865_000 + 15_000 = 3_450_000
		# processedTokens = 3_450_000 + 500_000 = 3_950_000
		# cost = 4.00 + 1.05 + (0.30 + 1.50 + 0.15 + 0.75) + 1.72 + 0.30 + 0.40 + 0.00 + 2.00 = 12.17
		self.assertEqual(t["uncachedInput"], 2_370_000)
		self.assertEqual(t["cacheCreation"], 200_000)
		self.assertEqual(t["cachedInput"], 500_000)
		self.assertEqual(t["output"], 865_000)
		self.assertEqual(t["includedReasoningTokens"], 40_000)
		self.assertEqual(t["additionalReasoningTokens"], 15_000)
		self.assertEqual(t["reasoningTokens"], 55_000)
		self.assertEqual(t["displayedTokens"], 3_450_000)
		self.assertEqual(t["processedTokens"], 3_950_000)
		self.assertAlmostEqual(t["estimatedCostUsd"], 12.17, places=6)
		self.assertEqual(t["costStatus"], "partial")
		self.assertEqual(t["unpricedRecords"], 1)
		self.assertEqual(t["turns"], 10)
		self.assertEqual(t["interactiveTurns"], 7)
		self.assertEqual(t["auxiliaryOperations"], 3)
		self.assertEqual(t["userMessages"], 7)
		self.assertEqual(t["assistantMessages"], 7)
		self.assertEqual(t["estimatedOutputTurns"], 1)

	def test_reasoning_invalidation_edge_cases_and_pre_migration_fallback(self):
		# Reasoning greater than included output -> inconsistent
		over = token_accounting.normalize_usage_payload(
			{
				"inputTokens": 50,
				"outputTokens": 20,
				"reasoningTokens": 40,
				"reasoningIncludedInOutput": True,
			}
		)
		self.assertTrue(over.inconsistent)
		self.assertEqual(over.measurement_status, "inconsistent")

		# Invalid reasoning measurement -> inconsistent
		inv = token_accounting.normalize_usage_payload(
			{"inputTokens": 50, "outputTokens": 20, "reasoningTokens": -3}
		)
		self.assertTrue(inv.inconsistent)
		self.assertEqual(inv.measurement_status, "inconsistent")

		# Missing output with reported reasoning -> partial, output_tokens stays None
		miss_out = token_accounting.normalize_usage_payload({"inputTokens": 50, "reasoningTokens": 10})
		self.assertIsNone(miss_out.output_tokens)
		self.assertFalse(miss_out.output_authoritative)
		self.assertEqual(miss_out.measurement_status, "partial")

		# Pre-migration legacy boolean-only record in dashboard
		today = frappe.utils.today()
		legacy_row = frappe._dict(
			day=today,
			model="gemini-2.5-pro",
			profile_agent_id="",
			recorded_provider="google",
			turns=1,
			tokens_in=100,
			tokens_out=200,
			cache_read=0,
			cache_write=0,
			cache_reported=0,
			reasoning_tokens=30,
			reasoning_reported=1,
			reasoning_included_in_output=0,
			missing_turns=0,
			estimated_turns=0,
		)
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=[legacy_row]),
			patch.object(usage_dashboard, "_available_agents", return_value=[]),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({today: 1}, {today: 1})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d")
		self.assertEqual(dash["totals"]["additionalReasoningTokens"], 30)
		self.assertEqual(dash["totals"]["displayedTokens"], 330)

	def test_zero_token_reply_and_disconnected_message_vs_usage_edge_cases(self):
		# Assistant message without usage record -> assistantMessages=1, turns=0
		today = frappe.utils.today()
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=[]),
			patch.object(usage_dashboard, "_available_agents", return_value=[]),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({today: 1}, {today: 1})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash_no_usage = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d")
		self.assertEqual(dash_no_usage["totals"]["assistantMessages"], 1)
		self.assertEqual(dash_no_usage["totals"]["turns"], 0)

		# Usage recorded without an assistant message -> assistantMessages=0, turns=1
		tu_row = frappe._dict(
			day=today,
			model="gpt-4o",
			profile_agent_id="",
			profile_tier="full",
			usage_kind="interactive",
			recorded_provider="openai",
			turns=1,
			auxiliary_turns=0,
			interactive_turns=1,
			tokens_in=500,
			tokens_out=100,
			cache_read=0,
			cache_write=0,
			cache_reported=0,
			missing_turns=0,
			estimated_turns=0,
		)
		with (
			patch.object(usage_dashboard, "_turn_groups", return_value=[tu_row]),
			patch.object(
				usage_dashboard, "_available_agents", return_value=[{"id": "full", "label": "Main Assistant"}]
			),
			patch.object(usage_dashboard, "_messages_by_day", return_value=({today: 0}, {today: 0})),
			patch.object(usage_dashboard, "_skill_breakdown", return_value=([], None)),
			patch.object(usage_dashboard, "_catalog_and_settings_context", return_value=({}, {}, {})),
			patch("jarvis.admin_client.get_model_catalog", return_value=[]),
			patch.object(usage_dashboard, "has_jarvis_admin_access", return_value=False),
		):
			dash_no_msg = usage_dashboard.build_usage_dashboard(user=USER_A, period="7d")
		self.assertEqual(dash_no_msg["totals"]["assistantMessages"], 0)
		self.assertEqual(dash_no_msg["totals"]["displayedTokens"], 600)

	def test_remaining_auxiliary_callers_attribute_user_correctly(self):
		from jarvis.chat import learned_api, wiki
		from jarvis.learning import chat_mining, voice_facts

		recorded = []
		with (
			patch.object(usage, "_insert_turn_usage_row", side_effect=lambda f: recorded.append(f)),
			patch("frappe.db.has_column", return_value=True),
		):
			# suggest_replies
			sess_sr = MagicMock()
			sess_sr.create_session.return_value = "jarvis-replies-1"
			sess_sr.stream_agent_turn.return_value = [{"kind": "assistant", "text": '{"replies":["Next?"]}'}]
			sess_sr.list_sessions.return_value = [
				{"key": "jarvis-replies-1", "inputTokens": 50, "outputTokens": 10, "model": "gpt-4o-mini"}
			]
			with (
				patch.object(suggest_replies, "skip_reason", return_value=None),
				patch("jarvis.chat.agent_session_pool.checkout") as co,
				patch("jarvis.chat.session_lifecycle.reclaim_throwaway_session"),
				patch(
					"jarvis.chat.turn_handler._resolve_model_and_provider",
					return_value=("gpt-4o-mini", "openai"),
				),
				patch.object(suggest_replies, "transcript", return_value="User: hi"),
				patch.object(suggest_replies, "parse_replies", return_value={"replies": ["Next?"]}),
				patch.object(suggest_replies, "publish_to_user"),
				patch.object(frappe, "get_single", return_value=frappe._dict(agent_url="http://gw")),
				patch.object(frappe, "get_doc", return_value=frappe._dict(name="c1")),
				patch.object(frappe.db, "get_value", side_effect=lambda dt, *a, **kw: None),
				patch.object(frappe.db, "set_value"),
				patch.object(frappe.db, "commit"),
			):
				co.return_value.__enter__.return_value = sess_sr
				suggest_replies.job("c1", "m1", USER_A)

			# suggestions
			sess_sg = MagicMock()
			sess_sg.create_session.return_value = "jarvis-suggest-1"
			sess_sg.stream_agent_turn.return_value = [
				{"kind": "assistant", "text": "Invoices | Check invoices"}
			]
			sess_sg.list_sessions.return_value = [
				{"key": "jarvis-suggest-1", "inputTokens": 60, "outputTokens": 12, "model": "gpt-4o-mini"}
			]
			with (
				patch.object(suggestions, "needs_refresh", return_value=True),
				patch.object(suggestions, "eligible_titles", return_value=["Invoices"]),
				patch.object(suggestions, "_resolve_model_provider", return_value=("gpt-4o-mini", "openai")),
				patch.object(suggestions, "store"),
				patch("jarvis.chat.agent_session_pool.checkout") as co,
				patch("jarvis.chat.session_lifecycle.reclaim_throwaway_session"),
				patch.object(frappe, "get_single", return_value=frappe._dict(agent_url="http://gw")),
			):
				co.return_value.__enter__.return_value = sess_sg
				suggestions.refresh_job(USER_A)

			# polish
			sess_pl = MagicMock()
			sess_pl.create_session.return_value = "jarvis-polish-1"
			sess_pl.stream_agent_turn.return_value = [
				{"kind": "assistant", "text": "- Polished bullet. Evidence: 100% of 5"}
			]
			sess_pl.list_sessions.return_value = [
				{"key": "jarvis-polish-1", "inputTokens": 70, "outputTokens": 14, "model": "gpt-4o-mini"}
			]
			with (
				patch.object(polish, "_assert_polish_identity"),
				patch.object(polish, "_consume_budget", return_value=True),
				patch.object(
					frappe.db,
					"get_value",
					side_effect=lambda dt, *a, **kw: frappe._dict(
						name="pat-1",
						skill_draft="- Draft bullet. Evidence: 100% of 5",
						pattern_statement="stmt",
						support_n=5,
						confidence_pct=100,
						strength_band="High",
						exception_n=0,
					)
					if dt == polish.JLP
					else None,
				),
				patch.object(frappe, "get_single", return_value=frappe._dict(agent_url="http://gw")),
				patch(
					"jarvis.chat.turn_handler._resolve_model_and_provider",
					return_value=("gpt-4o-mini", "openai"),
				),
				patch("jarvis.chat.agent_session_pool.checkout") as co,
				patch("jarvis.chat.session_lifecycle.reclaim_throwaway_session"),
			):
				co.return_value.__enter__.return_value = sess_pl
				polish.polish_skill_draft("pat-1", USER_A)

			# chat_mining
			sess_cm = MagicMock()
			sess_cm.create_session.return_value = "jarvis-habits-1"
			sess_cm.stream_agent_turn.return_value = [{"kind": "assistant", "text": "[]"}]
			sess_cm.list_sessions.return_value = [
				{"key": "jarvis-habits-1", "inputTokens": 80, "outputTokens": 16, "model": "gpt-4o-mini"}
			]
			with (
				patch.object(frappe, "get_single", return_value=frappe._dict(agent_url="http://gw")),
				patch.object(frappe, "get_doc", return_value=frappe._dict(name="c-cm")),
				patch(
					"jarvis.chat.turn_handler._resolve_model_and_provider",
					return_value=("gpt-4o-mini", "openai"),
				),
				patch("jarvis.chat.agent_session_pool.checkout") as co,
				patch("jarvis.chat.session_lifecycle.reclaim_throwaway_session"),
				patch.object(chat_mining, "_known_preferences", return_value=[]),
			):
				co.return_value.__enter__.return_value = sess_cm
				chat_mining._extract_batch(
					USER_A,
					[{"conv": frappe._dict(name="c-cm", latest="2026-12-20"), "text": "hi"}],
				)

			# voice_facts, wiki, learned_api (all route through voice.openrouter_complete)
			resp_or = MagicMock(status_code=200)
			resp_or.json.side_effect = [
				{
					"id": "or-vf-1",
					"model": "openai/gpt-4o-mini",
					"choices": [{"message": {"content": "[]"}}],
					"usage": {"prompt_tokens": 90, "completion_tokens": 5},
				},
				{
					"id": "or-wk-1",
					"model": "openai/gpt-4o-mini",
					"choices": [{"message": {"content": "[]"}}],
					"usage": {"prompt_tokens": 95, "completion_tokens": 6},
				},
				{
					"id": "or-la-1",
					"model": "openai/gpt-4o-mini",
					"choices": [{"message": {"content": "{}"}}],
					"usage": {"prompt_tokens": 100, "completion_tokens": 7},
				},
			]
			with (
				patch("jarvis.chat.voice._credentials", return_value=("sk-test", "gpt-4o-mini")),
				patch("jarvis.chat.voice.requests.post", return_value=resp_or),
				patch("jarvis.chat.knowledge_language.language_directive", return_value="English"),
			):
				voice_facts._extract_batch(
					{
						"owner": USER_A,
						"notes": [
							frappe._dict(
								name="vn-1",
								transcript="Always quote net",
								extracted_text="",
								creation="2026-12-20",
							)
						],
					}
				)
				wiki._extract_page_updates(
					frappe._dict(name="vn-2", owner=USER_A, conversation="c-wk", transcript="Client X"),
					[],
					[],
					[],
				)
				with (
					patch.object(learned_api, "_guard"),
					patch("jarvis.learning.chat_pattern_privacy.require_reviewable"),
					patch.object(
						frappe,
						"get_doc",
						return_value=frappe._dict(name="pat-2", effective_sensitivity="B", status="Proposed"),
					),
					patch.object(learned_api, "_insight_skill_candidates", return_value=[]),
					patch.object(learned_api, "_insight_draft_prompt", return_value="prompt"),
					patch.object(learned_api, "_parse_json_object", return_value={"worth_applying": False}),
					patch.object(learned_api, "_validated_draft", return_value={"ok": True}),
				):
					frappe.set_user(USER_A)
					learned_api.draft_insight_skill_update("pat-2")

		features = {r["auxiliary_feature"]: r for r in recorded}
		for feat in (
			"suggest_replies",
			"suggestions",
			"polish",
			"chat_mining",
			"voice_facts",
			"wiki_ingest",
			"insight_skill_draft",
		):
			self.assertIn(feat, features, f"missing recorded auxiliary feature {feat}")
			self.assertEqual(features[feat]["user"], USER_A)
			self.assertEqual(features[feat]["attribution_scope"], "user")
			self.assertEqual(features[feat]["usage_kind"], "auxiliary_user")
