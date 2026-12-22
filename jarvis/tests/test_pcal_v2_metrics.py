"""R1a-AC13: metrics line and once-a-day alerts of the open-item index (design section 7, B6).

An alert is queued while a job runs and written AFTER the job's own commit or rollback, with a commit of its
own, so a rolled-back delta still leaves its Error Log row. Every test uses a company name that no other run
used, so the once-a-day Redis key of an earlier run cannot hide a row.

Run ONLY on the test site:
    bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_metrics
"""

import secrets
from datetime import timedelta
from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import now_datetime
from rq.timeouts import JobTimeoutException

from jarvis.api_errors import is_jarvis_error
from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.open_index import metrics, rebuild, state

KEY = "k" * 44


R1B_KINDS = (
	"no_progress",
	"refresh_overdue",
	"scheduler_down",
	"export_failed",
	"export_revoke_failed",
	"ledger_scope_failed",
	"updating_cap",
	"compute_failed",
	"precision_excess",
	"isolation_not_rr",
	"config_missing",
)


def _fresh_company() -> str:
	return f"_JPC2_Metrics Co {secrets.token_hex(6)}"


def _rows(title: str, digest: str) -> list[dict]:
	return frappe.get_all(
		"Error Log",
		filters={"method": title, "error": ["like", f"%company={digest}%"]},
		fields=["name", "method", "error"],
	)


class MetricsCase(TestCase):
	def setUp(self):
		patcher = patch.dict(frappe.conf, {"encryption_key": frappe.conf.get("encryption_key") or KEY})
		patcher.start()
		self.addCleanup(patcher.stop)
		self.addCleanup(self._clean)
		self.companies: list[str] = []
		metrics._reset_queue()

	def _company(self) -> str:
		company = _fresh_company()
		self.companies.append(company)
		return company

	def _clean(self):
		metrics._reset_queue()
		frappe.db.rollback()
		for company in self.companies:
			digest = read_log.company_digest_or(company, read_log.SITE_DIGEST)
			for kind in metrics.ALERT_KINDS:
				for row in _rows(metrics.error_title(kind), digest):
					frappe.delete_doc("Error Log", row["name"], force=True, ignore_permissions=True)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- test cleanup of rows the test committed

	# --- the metrics line -------------------------------------------------------------------------

	def _line(self, company, **fields) -> str:
		logger = MagicMock()
		with patch.object(frappe, "logger", return_value=logger):
			metrics.metrics_line("delta", company, **fields)
		self.assertEqual(logger.info.call_count, 1)
		args = logger.info.call_args.args
		return args[0] % args[1:] if len(args) > 1 else args[0]

	def test_metrics_line_has_no_company_name(self):
		company = self._company()
		line = self._line(
			company,
			side="Receivable",
			rows=12,
			ms=340,
			rss_delta_kb=2048,
			build_version=4611686018427387904,
			sources=("ple", "invoice"),
		)
		digest = read_log.company_digest(company)
		self.assertIn(f"company={digest}", line)
		self.assertNotIn(company, line)
		self.assertNotIn("Metrics Co", line)
		for expected in (
			"op=delta",
			"side=Receivable",
			"rows=12",
			"ms=340",
			"rss_delta_kb=2048",
			"build_version=4611686018427387904",
			"sources=ple,invoice",
		):
			self.assertIn(expected, line)

	def test_metrics_line_without_encryption_key_uses_site_digest(self):
		company = self._company()
		with patch.dict(frappe.conf, {"encryption_key": None}):
			line = self._line(company, rows=1)
		self.assertIn(f"company={read_log.SITE_DIGEST}", line)
		self.assertNotIn(company, line)

	def test_metrics_line_text_values_are_checked(self):
		company = self._company()
		line = self._line(company, side=company, sources=("ple", f"x {company}"))
		self.assertNotIn(company, line)
		self.assertIn("side=unknown", line)
		self.assertIn("sources=ple,unknown", line)

	def test_metrics_line_error_level_writes_one_error_line_without_the_name(self):
		company = self._company()
		logger = MagicMock()
		with patch.object(frappe, "logger", return_value=logger):
			metrics.metrics_line("reproof", company, level="error", verdict="miss", missed=2)
		logger.info.assert_not_called()
		self.assertEqual(logger.error.call_count, 1)
		line = logger.error.call_args.args[0]
		self.assertIn("verdict=miss", line)
		self.assertIn("missed=2", line)
		self.assertNotIn(company, line)

	def test_metrics_line_never_raises(self):
		with patch.object(frappe, "logger", side_effect=RuntimeError("log down")):
			metrics.metrics_line("delta", self._company(), rows=1)

	def test_metrics_line_reraises_a_job_deadline(self):
		for deadline in (TimeoutError("deadline"), JobTimeoutException("deadline")):
			with patch.object(frappe, "logger", side_effect=deadline), self.assertRaises(type(deadline)):
				metrics.metrics_line("delta", self._company(), rows=1)

	# --- titles -----------------------------------------------------------------------------------

	def test_error_title_prefix(self):
		self.assertEqual(metrics.error_title("delta"), "jarvis.payment_calendar.delta")
		for kind in metrics.ALERT_KINDS:
			title = metrics.error_title(kind)
			self.assertTrue(title.startswith("jarvis.payment_calendar."))
			# the rule that forwards an Error Log row to the Jarvis error feed
			self.assertTrue(is_jarvis_error(title, ""))
		self.assertEqual(
			metrics.ALERT_KINDS,
			(
				"delta_over_budget",
				"rebuild_failed",
				"reconcile_mismatch",
				"permission_drift",
				"queue_backlog",
				"seen_set_dropped",
				"index_missing",
				"enqueue_failed",
				"purge_failed",
				"no_progress",
				"refresh_overdue",
				"scheduler_down",
				"export_failed",
				"export_revoke_failed",
				"ledger_scope_failed",
				"ledger_rule_withheld",
				"ledger_rule_stale_rows",
				"updating_cap",
				"compute_failed",
				"precision_excess",
				"isolation_not_rr",
				"config_missing",
				"duck_unusable",
				"duck_flip_stalled",
				"duck_low_disk",
				"duck_parity",
				"duck_restore_rebuild",
				"duck_replace_cap",
				"duck_stale",
				"duck_build_failed",
				"duck_host_split",
				"duck_rebuild_cap",
				"duck_lease_full",
				"duck_lock_error",
				"duck_read_error",
				"slot_wait",
				"duck_parity_retry_expired",
				"duck_publish_retry_expired",
				"open_selector_failed",
				"open_selector_miss",
				"open_selector_summary_failed",
				"open_selector_canary_miss",
				"open_selector_reconcile_miss",
				"open_selector_hold_read_failed",
			),
		)

	# --- alerts -----------------------------------------------------------------------------------

	def test_alert_once_per_company_per_day(self):
		company, other = self._company(), self._company()
		title = metrics.error_title("delta_over_budget")
		digest, other_digest = (read_log.company_digest(name) for name in (company, other))
		for _ in range(3):
			metrics.queue_alert("delta_over_budget", company, "ms=130000 budget_ms=120000")
			metrics.flush_alerts()
		self.assertEqual(len(_rows(title, digest)), 1)
		# a second company and a second kind each get their own row
		metrics.queue_alert("delta_over_budget", other, "ms=130000")
		metrics.queue_alert("rebuild_failed", company, "code=lock_lost")
		metrics.flush_alerts()
		self.assertEqual(len(_rows(title, other_digest)), 1)
		self.assertEqual(len(_rows(metrics.error_title("rebuild_failed"), digest)), 1)
		self.assertEqual(len(_rows(title, digest)), 1)

	def test_slot_wait_is_not_queue_backlog(self):
		company = self._company()
		digest = read_log.company_digest(company)
		now = now_datetime()
		row = state.IndexState(
			company=company,
			building_version=42,
			rebuild_checkpoint={"parked_at": (now - timedelta(minutes=61)).isoformat()},
		)
		for _ in range(2):
			rebuild.check_waiting(row, now=now, bench_park_count=3)
			metrics.flush_alerts()
		waiting = _rows(metrics.error_title("slot_wait"), digest)
		self.assertEqual(len(waiting), 1)
		self.assertIn("bench_park_count=3", waiting[0]["error"])
		self.assertEqual(_rows(metrics.error_title("queue_backlog"), digest), [])

	def test_index_missing_alert_kind(self):
		company = self._company()
		digest = read_log.company_digest(company)
		message = "doctype=Payment Ledger Entry index=against_voucher_no_against_voucher_type_index"
		metrics.queue_alert("index_missing", company, message)
		metrics.flush_alerts()
		rows = _rows(metrics.error_title("index_missing"), digest)
		self.assertEqual(len(rows), 1)
		self.assertIn("index=against_voucher_no", rows[0]["error"])
		self.assertNotIn(company, rows[0]["error"])

	def test_same_alert_queued_twice_in_one_run_is_one_row(self):
		company = self._company()
		for _ in range(2):
			metrics.queue_alert("reconcile_mismatch", company, "rows=3")
		metrics.flush_alerts()
		digest = read_log.company_digest(company)
		self.assertEqual(len(_rows(metrics.error_title("reconcile_mismatch"), digest)), 1)

	def test_window_is_one_day(self):
		company = self._company()
		with patch.object(read_log, "close_window", wraps=read_log.close_window) as spy:
			metrics.queue_alert("queue_backlog", company, "age_s=900")
			metrics.flush_alerts()
		self.assertEqual(spy.call_count, 1)
		digest = read_log.company_digest(company)
		# the key is (kind, digest): the operation names the kind, the class names the digest
		operation, exception_class, window = spy.call_args.args
		self.assertIn("queue_backlog", operation)
		self.assertEqual(exception_class, digest)
		self.assertEqual(window, 86_400)

	def test_window_key_holds_the_build_version_when_given(self):
		"""OPS-m8: a failure of a NEW build is not hidden by the alert of the first build in the same day."""
		company = self._company()
		digest = read_log.company_digest(company)
		title = metrics.error_title("rebuild_failed")
		for build_version, count in ((11, 1), (11, 1), (22, 2)):
			metrics.queue_alert("rebuild_failed", company, "code=a", build_version=build_version)
			metrics.flush_alerts()
			self.assertEqual(len(_rows(title, digest)), count, build_version)

	def test_window_without_build_version_is_unchanged(self):
		company = self._company()
		with patch.object(read_log, "close_window", wraps=read_log.close_window) as spy:
			metrics.queue_alert("queue_backlog", company, "age_s=900")
			metrics.flush_alerts()
		self.assertEqual(spy.call_args.args[0], "pcal2:queue_backlog")

	def test_site_alert_with_an_empty_company(self):
		metrics.queue_alert("enqueue_failed", "", "enqueue_failed op=purge_sitewide")
		self.assertIn(("enqueue_failed", read_log.SITE_DIGEST), metrics._queue())

	def test_queue_alert_writes_nothing_until_flush(self):
		company = self._company()
		digest = read_log.company_digest(company)
		metrics.queue_alert("permission_drift", company, "doctypes=2")
		self.assertEqual(_rows(metrics.error_title("permission_drift"), digest), [])
		metrics.flush_alerts()
		self.assertEqual(len(_rows(metrics.error_title("permission_drift"), digest)), 1)

	def test_alert_survives_rolled_back_delta(self):
		company = self._company()
		digest = read_log.company_digest(company)
		title = metrics.error_title("delta_over_budget")
		# the delta's own work, then a failure: the queue lives on frappe.local, not in the transaction
		frappe.db.sql("SELECT 1")
		metrics.queue_alert("delta_over_budget", company, "ms=130000")
		frappe.db.rollback()
		metrics.flush_alerts()
		# a later rollback must not take the row away: flush_alerts committed it (B6)
		frappe.db.rollback()
		self.assertEqual(len(_rows(title, digest)), 1)

	def test_flush_commits_after_each_write(self):
		# This Frappe keeps an Error Log row through a rollback, so the order is checked by the calls: the
		# commit that makes the row durable (B6) must come after the write and belong to flush_alerts.
		company = self._company()
		order = []
		manager = MagicMock()
		manager.write.side_effect = lambda *args, **kwargs: order.append("write")
		manager.commit.side_effect = lambda: order.append("commit")
		metrics.queue_alert("rebuild_failed", company, "code=a")
		metrics.queue_alert("queue_backlog", company, "age_s=1")
		with (
			patch.object(frappe, "log_error", manager.write),
			patch.object(frappe.db, "commit", manager.commit),
		):
			metrics.flush_alerts()
		self.assertEqual(order, ["write", "commit", "write", "commit"])
		with patch.object(frappe.db, "commit", manager.commit):
			order.clear()
			metrics.flush_alerts()
		self.assertEqual(order, [])

	def test_failed_commit_does_not_suppress_alert(self):
		company = self._company()
		metrics.queue_alert("rebuild_failed", company, "code=a")
		with patch.object(frappe.db, "commit", side_effect=RuntimeError("commit failed")):
			metrics.flush_alerts()
		# the once-a-day window was not closed, so the next run writes the alert again
		metrics.queue_alert("rebuild_failed", company, "code=a")
		with patch.object(frappe, "log_error", wraps=frappe.log_error) as write:
			metrics.flush_alerts()
		self.assertEqual(write.call_count, 1)

	def test_flush_empties_the_queue(self):
		company = self._company()
		metrics.queue_alert("seen_set_dropped", company, "bytes=1000001")
		metrics.flush_alerts()
		with patch.object(frappe, "log_error") as write:
			metrics.flush_alerts()
		write.assert_not_called()

	def test_redis_down_alert_still_logged(self):
		company = self._company()
		digest = read_log.company_digest(company)
		with patch.object(frappe.cache, "execute_command", side_effect=ConnectionError("redis down")):
			metrics.queue_alert("rebuild_failed", company, "code=boom")
			metrics.flush_alerts()
		frappe.db.rollback()
		self.assertEqual(len(_rows(metrics.error_title("rebuild_failed"), digest)), 1)

	def test_message_holds_digest_not_name(self):
		company = self._company()
		digest = read_log.company_digest(company)
		metrics.queue_alert("rebuild_failed", company, f"company {company} failed amount=1,500.00")
		metrics.flush_alerts()
		(row,) = _rows(metrics.error_title("rebuild_failed"), digest)
		self.assertNotIn(company, row["error"])
		self.assertNotIn("1,500", row["error"])
		self.assertIn(f"company={digest}", row["error"])

	def test_r1b_kinds_queue_without_error(self):
		"""BN-24: every listed alert kind queues without error."""
		for kind in R1B_KINDS:
			company = self._company()
			metrics.queue_alert(kind, company, "count=1")
			self.assertIn(kind, {key[0] for key in metrics._queue()}, kind)
		self.assertEqual(len(R1B_KINDS), 11)

	def test_unknown_kind_is_refused(self):
		with self.assertRaises(ValueError):
			metrics.queue_alert("not_a_kind", self._company(), "x")

	def test_one_failed_write_does_not_stop_the_next_alert(self):
		company = self._company()
		digest = read_log.company_digest(company)
		real = frappe.log_error
		calls = []

		def flaky(title, *args, **kwargs):
			calls.append(title)
			if len(calls) == 1:
				raise ValueError("insert failed")
			return real(title, *args, **kwargs)

		metrics.queue_alert("rebuild_failed", company, "code=a")
		metrics.queue_alert("queue_backlog", company, "age_s=1")
		with patch.object(frappe, "log_error", side_effect=flaky):
			metrics.flush_alerts()
		self.assertEqual(len(calls), 2)
		self.assertEqual(len(_rows(metrics.error_title("queue_backlog"), digest)), 1)

	# --- error_detail (review cycle 1, m5) -----------------------------------------------------------

	def test_error_detail_is_class_only_for_a_plain_error(self):
		self.assertEqual(metrics.error_detail(ValueError("secret company name")), "class=ValueError")
		self.assertEqual(
			metrics.error_detail(ValueError(1146)), "class=ValueError"
		)  # no errno: not a database error
		self.assertEqual(metrics.error_detail(KeyError()), "class=KeyError")

	def test_error_detail_adds_errno_of_a_database_error(self):
		text = metrics.error_detail(frappe.db.ProgrammingError(1146, "Table 'tabX Co' doesn't exist"))
		self.assertEqual(text, "class=ProgrammingError errno=1146")
		self.assertNotIn("Co", text)  # the message text never leaves
		for args in ((), ("no number",), (True, "bool is no errno")):
			with self.subTest(args=args):
				self.assertEqual(
					metrics.error_detail(frappe.db.OperationalError(*args)), "class=OperationalError"
				)

	def test_error_detail_is_a_valid_alert_message(self):
		company = self._company()
		detail = metrics.error_detail(frappe.db.OperationalError(1205, "lock wait"))
		metrics.queue_alert("open_selector_failed", company, f"select failed {detail} phase=select")
		metrics.flush_alerts()
		rows = _rows(metrics.error_title("open_selector_failed"), read_log.company_digest(company))
		self.assertEqual(len(rows), 1)
		self.assertIn("errno=1205", rows[0].error)
