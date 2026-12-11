# PLAN-QUESTION: The fallback verifies db_password marks only. It cannot verify a replaced encryption_key.
"""Check the Payment Calendar v2 runbook and read metrics (R1b-AC48)."""

from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from jarvis.payment_calendar import api_v2
from jarvis.payment_calendar.v2 import book_sources, switches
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
		cls.go_live = cls.runbook.partition("### Go-live (switch)\n")[2].split("\n### ", 1)[0]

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
		revert = self.runbook.split("### Revert the v2 index release", 1)[1]
		self.assertIn('bench --site "$SITE" clear-cache', revert)
		self.assertIn("bench restart", revert)

	def test_runbook_lists_every_switch_schedule_path(self):
		prefix = "jarvis.payment_calendar.v2.schedule."
		expected = [
			("pcal_tick", "*/5 * * * *", "every 5 min", "every 4-8 min"),
			("pcal_duck_turns", "*/5 * * * *", "every 5 min", "every 4-8 min"),
			("pcal_export_janitor", "*/10 * * * *", "every 10 min", "every 8-12 min"),
			("pcal_warm", "*/10 * * * *", "every 10 min", "every 8-12 min"),
			("pcal_duck_janitor", "7 * * * *", "hourly at :07", "hourly at :08"),
			("pcal_daily", "17 1 * * *", "daily at 01:17", "daily at 01:20"),
			("pcal_parity_due", "17 1 * * *", "daily at 01:17", "daily at 01:20"),
		]
		rows = [
			tuple(cell.strip(" `") for cell in line.split("|")[1:5])
			for line in self.go_live.splitlines()
			if line.startswith(f"| `{prefix}")
		]
		self.assertCountEqual(rows, [(prefix + name, cron, v15, v16) for name, cron, v15, v16 in expected])

	def test_runbook_has_go_live_watch_and_triggers(self):
		watch = " ".join(self._go_live_section("Go-live watch").split())
		for detail in (
			"72 h",
			"every 12 h",
			"3-7 days",
			'bench --site "$SITE" execute jarvis.payment_calendar.v2.schedule.health',
			"`last_execution`",
			"1440 pixels in light mode",
			"more than 30 min for more than 60 min",
			"more than 2 sites in one hour",
			"more than 20 `jarvis.payment_calendar.*` Error Log rows per site per hour",
			"`rebuild_failed reason=auto_retry`",
			"gate reason `in_test`",
			"`slot_wait` is information only",
			"any confirmed wrong figure",
			"above 1 % of v2 requests for one hour",
			"does not clear within 24 h",
			"within 10 min per bench",
			"next hotfix release",
		):
			with self.subTest(detail=detail):
				self.assertIn(detail, watch)

	def test_runbook_has_stop_key_resume_cap_and_stale_build_steps(self):
		for key in ("pcal_v2_jobs_disabled", "pcal_duckdb_disabled"):
			for prefix in ('bench --site "$SITE" set-config', "bench set-config -g"):
				for value in ("1", "None"):
					command = f"{prefix} {key} {value}"
					with self.subTest(command=command):
						self.assertIn(command, self.go_live)
		recovery = " ".join(self._go_live_section("Recover a build").split())
		for detail in (
			"`ResumeCap`",
			"`RESUME_RETRY_AFTER` (6 h)",
			"at most once in 24 h",
			"`rebuild_failed reason=auto_retry`",
			"`queue_backlog`",
			"`slot_wait`",
			"`duck_pending`",
			"`pcal_duck_turns`",
			"`recover_if_stale`",
			"MariaDB",
		):
			with self.subTest(detail=detail):
				self.assertIn(detail, recovery)

	def test_runbook_has_revert_switch_steps(self):
		revert = " ".join(self._go_live_section("Revert SWITCH").split())
		for detail in (
			"`pcal_v2_jobs_disabled`",
			"Keep the v2 preparation and v1 removal releases deployed",
			"Set `API_ENABLED` and `TRIGGERS_ENABLED` to `False`",
			"The site has no Payment Calendar after the revert",
			"turn off the chat hand-off",
			"`PAYMENT_CALENDAR_HANDOFF_ON` to `False` in `jarvis/chat/turn_handler.py`",
			"v2 API returns `forbidden`",
			'bench --site "$SITE" migrate',
			"7 Scheduled Job Type rows",
			"returns `stopped`",
			"48 h after the revert",
			'bench --site "$SITE" execute jarvis.payment_calendar.v2.export_job.janitor',
			"`test_jarvis`",
			"develop revert tree",
			"Migrate back to the v2 launch tree",
		):
			with self.subTest(detail=detail):
				self.assertIn(detail, revert)

	def test_runbook_has_ci_env_and_first_open_under_stop_key(self):
		health = " ".join(self._go_live_section("Check health and the job gate").split())
		for detail in ("`jobs_allowed`", "`CI`", "`execute_job`", "test mode", "`in_test`", "Remove `CI`"):
			with self.subTest(detail=detail):
				self.assertIn(detail, health)
		stop = " ".join(self._go_live_section("Stop v2 background work").split())
		for detail in (
			"first page open",
			"**Preparing** with no percent",
			"creates no Index State",
			"queues no job",
			"sends no alert",
			"the next page open starts the first fill",
		):
			with self.subTest(detail=detail):
				self.assertIn(detail, stop)

	def _go_live_section(self, title):
		return self.go_live.partition(f"#### {title}\n")[2].split("\n#### ", 1)[0]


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
		self.enterContext(switches.triggers_on_in_test(False))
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
