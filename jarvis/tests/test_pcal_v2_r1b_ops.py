# PLAN-QUESTION: The fallback verifies db_password marks only. It cannot verify a replaced encryption_key.
"""Check the Payment Calendar v2 runbook and read metrics (R1b-AC48)."""

from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import api_v2
from jarvis.payment_calendar.v2 import book_sources, constants
from jarvis.tests.pcal_v2_api_case import V2ApiCase

RUNBOOK_PATH = Path(__file__).resolve().parents[2] / "docs" / "architecture" / "payment-calendar.md"
RUNBOOK_HEADING = "## Payment Calendar v2 runbook"
ALERT_KINDS = (
	"no_progress",
	"refresh_overdue",
	"scheduler_down",
	"export_failed",
	"updating_cap",
	"compute_failed",
	"precision_excess",
	"isolation_not_rr",
	"config_missing",
	"index_missing",
	"permission_drift",
)


class TestRunbook(TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.runbook = (
			RUNBOOK_PATH.read_text(encoding="utf-8").partition(RUNBOOK_HEADING)[2].split("\n## ", 1)[0]
		)

	def test_runbook_lists_every_r1b_alert_kind(self):
		for kind in ALERT_KINDS:
			with self.subTest(kind=kind):
				self.assertIn(f"| `{kind}` |", self.runbook)

	def test_runbook_mentions_both_flags(self):
		for flag in ("API_ENABLED", "TRIGGERS_ENABLED"):
			with self.subTest(flag=flag):
				self.assertIn(f"`{flag}`", self.runbook)

	def test_runbook_covers_index_alerts_errors_and_revert(self):
		for kind in (
			"enqueue_failed",
			"queue_backlog",
			"rebuild_failed",
			"reconcile_mismatch",
			"delta_over_budget",
			"seen_set_dropped",
			"purge_failed",
		):
			with self.subTest(kind=kind):
				self.assertIn(f"| `{kind}` |", self.runbook)
		self.assertIn("`reason=internal_error`", self.runbook)
		self.assertIn("`jarvis.payment_calendar.<op>`", self.runbook)
		revert = self.runbook.split("### Revert R1b", 1)[1]
		self.assertIn('bench --site "$SITE" clear-cache', revert)
		self.assertIn("bench restart", revert)


class TestReadMetrics(V2ApiCase, TestCase):
	def test_metrics_line_fields_per_read(self):
		company = "_JPC2_ops"
		ym = "2026-12"
		gate = SimpleNamespace(company=company, allowed_sides=("Receivable", "Payable"))
		snap = SimpleNamespace(updating=SimpleNamespace(vouchers=("_JPC2_private_voucher",)))
		answers = {
			("Receivable", "due"): {ym: book_sources.BookAnswer("cache", {}, "ready")},
			("Payable", "due"): {ym: book_sources.BookAnswer("live", {}, "ready", rows_spent=2)},
		}
		cases = (
			("get_overview", {}, {}, "index", "-", "-", "0"),
			("get_calendar", {"view": "due", "ym": ym}, {}, "mixed", "-", "due", "2"),
			(
				"get_list",
				{"kind": "adjustments", "side": "payable"},
				{"state": "ready"},
				"index",
				"payable",
				"-",
				"0",
			),
		)
		self.enterContext(patch.object(constants, "TRIGGERS_ENABLED", False))
		self.enterContext(patch.object(api_v2, "refresh_actor_access"))
		self.enterContext(patch.object(api_v2.pcal_gate, "entry", return_value=gate))
		self.enterContext(patch.object(api_v2.calendar, "_store_live"))
		self.enterContext(patch.object(api_v2.calendar, "_calendar_data", return_value={}))
		self.enterContext(patch.object(book_sources, "read_months", return_value=answers))
		self.enterContext(
			patch.object(
				api_v2.calendar,
				"routed_read",
				side_effect=lambda gate, op, args, read: (read(gate, snap), gate, snap),
			)
		)
		logger = self.enterContext(patch.object(frappe, "logger"))
		route = self.enterContext(patch.object(api_v2.overview, "routed_read"))

		for method, kwargs, data, source, side, view, rows in cases:
			with self.subTest(method=method):
				logger.reset_mock()
				route.return_value = (data, gate, snap)
				self.assertTrue(getattr(api_v2, method)(company=company, **kwargs)["ok"])
				logger.assert_called_once_with("payment_calendar")
				logger.return_value.info.assert_called_once()
				line = logger.return_value.info.call_args.args[0]
				prefix, *pairs = line.split()
				self.assertEqual(prefix, "pcal2_metrics")
				fields = dict(pair.split("=", 1) for pair in pairs)
				self.assertEqual(fields["op"], f"api_v2.{method}")
				self.assertEqual(fields["source"], source)
				self.assertEqual(fields["side"], side)
				self.assertEqual(fields["view"], view)
				self.assertEqual(fields["rows"], rows)
				self.assertEqual(fields["updating"], "1")
				self.assertEqual(fields["reason"], "ready")
				for field in ("company", "ms", "rss_delta_kb", "ple_since"):
					self.assertIn(field, fields)
				if source == "mixed":
					self.assertEqual(fields["month_sources"], f"{ym}:due:cache.live")
				else:
					self.assertNotIn("month_sources", fields)
				self.assertNotIn("duck_miss", fields)
				self.assertNotIn(company, line)
				self.assertNotIn("_JPC2_private_voucher", line)
