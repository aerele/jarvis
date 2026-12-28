"""Schedule and health checks without a database or RQ worker."""

import logging
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import frappe

from jarvis.payment_calendar.duck import jobs as duck_jobs
from jarvis.payment_calendar.duck import parity
from jarvis.payment_calendar.open_index import (
	bench_slots,
	jobs,
	metrics,
	open_selector,
	purge,
	rebuild,
	rebuild_flip,
	state,
)
from jarvis.payment_calendar.open_index.constants import (
	DELTA_SLICE_S,
	DOCTYPE_BUILD_SUMMARY,
	DOCTYPE_STATE,
	REBUILD_SLICE_S,
)
from jarvis.payment_calendar.open_index.lock import WriterBusy
from jarvis.payment_calendar.v2 import constants, export_job, schedule, switches, triggers, warm

_NOW = datetime(2026, 12, 6, 12)
_SELECTOR_IDLE = {"on": 0, "fell_back": 0, "failed": 0, "held": 0}
_FIRST = "_JPC2_SchedulePrivateFirst"
_SECOND = "_JPC2_SchedulePrivateSecond"


class TestScheduleImports(TestCase):
	def test_all_scheduler_hooks_resolve_without_erpnext(self):
		result = subprocess.run(
			[
				sys.executable,
				"-c",
				"""
import sys
from importlib import import_module

for name in ("erpnext", "erpnext.accounts", "erpnext.accounts.utils"):
    sys.modules[name] = None

from jarvis.hooks import scheduler_events

methods = [
    method
    for entries in scheduler_events["cron"].values()
    for method in entries
    if method.startswith("jarvis.payment_calendar.v2.schedule.")
]
assert len(methods) == 7, methods
for method in methods:
    module, name = method.rsplit(".", 1)
    assert callable(getattr(import_module(module), name)), method
""",
			],
			cwd=Path(__file__).resolve().parents[2],
			capture_output=True,
			text=True,
			timeout=30,
			check=False,
		)
		self.assertEqual(result.returncode, 0, result.stderr)


class ScheduleCase(TestCase):
	def setUp(self):
		self.db = self.start_patch(self.patch_local("db", Mock()))
		self.db.table_exists.return_value = True
		self.start_patch(self.patch_local("site", "test_jarvis"))
		self.start_patch(patch.object(schedule, "now_datetime", return_value=_NOW))
		self.start_patch(patch.object(schedule, "monotonic", return_value=0))
		self.allowed = self.start_patch(patch.object(switches, "jobs_allowed", return_value=True))
		self.line = self.start_patch(patch.object(metrics, "metrics_line"))
		self.flush = self.start_patch(patch.object(metrics, "flush_alerts"))
		self.log = self.start_patch(patch.object(frappe, "log_error"))
		self.logger = self.start_patch(patch.object(frappe, "logger")).return_value
		self.start_patch(patch.object(jobs.redis_slots, "claim", return_value=True))
		self.start_patch(patch.object(state, "system_timezone", return_value="UTC"))
		self.start_patch(patch.object(state, "company_exists", return_value=True))
		self.rows = {}
		self.get_state = self.start_patch(patch.object(state, "get", side_effect=self.rows.get))
		self.delta = self.start_patch(patch.object(jobs, "enqueue_delta", return_value=True))
		self.reconcile = self.start_patch(patch.object(jobs, "enqueue_reconcile", return_value=True))
		self.periodic = self.start_patch(patch.object(rebuild, "start_rebuild", return_value=2))
		self.start_patch(patch.object(rebuild, "check_waiting"))
		self.tick_rows = self.start_patch(patch.object(rebuild, "active_or_building_rows", return_value=[]))
		self.index_health = self.start_patch(
			patch.object(
				rebuild,
				"index_health",
				return_value=({"ready": 0, "building": 0, "parked": 0, "failed": 0}, None),
			)
		)
		self.counts = self.start_patch(
			patch.object(open_selector, "selector_counts", return_value=dict(_SELECTOR_IDLE))
		)
		self.bench_park_count = schedule._bench_park_count
		self.start_patch(patch.object(schedule, "_bench_park_count", return_value=None))

	def start_patch(self, patcher):
		self.addCleanup(patcher.stop)
		return patcher.start()

	@staticmethod
	def patch_local(name, value):
		# A create=True patch removes an existing proxy attribute during cleanup.
		return patch.object(frappe.local, name, value, create=not hasattr(frappe.local, name))

	def add_row(self, company, **changes):
		fields = dict(
			company=company,
			index_format=state.INDEX_FORMAT,
			system_timezone="UTC",
			build_version=1,
			building_version=0,
			last_opened=_NOW,
			last_rebuild_at=_NOW,
			last_reconcile_at=_NOW,
			last_full_reconcile_at=_NOW,
		)
		row = state.IndexState(**(fields | changes))
		self.rows[company] = row
		return row

	def tick(self, *companies):
		self.tick_rows.return_value = [(company, False) for company in companies]
		schedule.pcal_tick()

	def test_wrappers_noop_when_jobs_not_allowed(self):
		self.allowed.return_value = False
		targets = (
			(schedule.pcal_duck_turns, duck_jobs, "scheduled_turns"),
			(schedule.pcal_warm, warm, "dispatch"),
			(schedule.pcal_duck_janitor, parity, "janitor"),
			(schedule.pcal_daily, purge, "retention_drop"),
			(schedule.pcal_parity_due, parity, "weekly"),
		)
		for wrapper, module, name in targets:
			with self.subTest(wrapper=wrapper.__name__), patch.object(module, name) as work:
				self.assertEqual(wrapper(), "stopped")
				work.assert_not_called()
		self.assertEqual(schedule.pcal_tick(), "stopped")
		self.tick_rows.assert_not_called()
		self.db.sql.assert_not_called()
		with patch.object(export_job, "janitor") as janitor:
			schedule.pcal_export_janitor()
		janitor.assert_called_once_with()

	def test_tick_deltas_only_for_opened_30_min(self):
		self.add_row(_FIRST, last_opened=_NOW - timedelta(minutes=31))
		self.add_row(_SECOND, last_opened=_NOW - timedelta(minutes=30))
		self.tick(_FIRST, _SECOND)
		self.delta.assert_called_once_with(_SECOND)
		self.tick_rows.assert_called_once_with(_NOW - timedelta(days=7), _NOW - timedelta(minutes=30))

	def test_tick_reconcile_cap_oldest_first(self):
		companies = [f"company-{i}" for i in range(6)]
		for company, hours in zip(companies, (6, 9, 8, 7, 5, None), strict=True):
			self.add_row(company, last_reconcile_at=None if hours is None else _NOW - timedelta(hours=hours))
		self.rows[companies[-1]].last_full_reconcile_at = None
		self.tick(*companies)
		self.assertEqual(
			self.reconcile.call_args_list,
			[call(companies[-1], True), *[call(companies[i], False) for i in (1, 2, 3)]],
		)

	def test_tick_first_fills_do_not_take_reconcile_slots(self):
		first_fills = [f"first-fill-{number}" for number in range(constants.RECONCILES_PER_TICK)]
		for company in first_fills:
			self.add_row(
				company,
				build_version=0,
				building_version=2,
				last_reconcile_at=None,
				last_full_reconcile_at=None,
			)
		self.add_row(_FIRST, last_full_reconcile_at=_NOW - timedelta(days=2))
		with patch.object(rebuild, "resume_if_dead"):
			self.tick(*first_fills, _FIRST)
		self.reconcile.assert_called_once_with(_FIRST, True)

	def test_tick_resumes_dead_not_queued(self):
		dead = self.add_row(_FIRST, building_version=2, building_heartbeat=_NOW - timedelta(hours=2))
		queued = self.add_row(
			_SECOND, building_version=3, building_large=1, building_heartbeat=dead.building_heartbeat
		)
		with (
			patch.object(rebuild, "now_datetime", return_value=_NOW),
			patch.object(
				jobs,
				"chain_job_status",
				side_effect=lambda job_id: "queued" if job_id == rebuild.pending_job_id(queued) else None,
			),
			patch.object(rebuild, "writer_lock", side_effect=WriterBusy) as writer,
			patch.object(bench_slots, "renew", return_value=True) as renew,
		):
			self.tick(_FIRST, _SECOND)
		writer.assert_called_once_with(_FIRST)
		renew.assert_called_once_with(_SECOND, "index")
		self.assertEqual(rebuild.check_waiting.call_count, 2)

	def test_tick_resumes_parked_when_slot_free(self):
		row = self.add_row(
			_FIRST,
			building_version=2,
			rebuild_checkpoint={"parked_at": (_NOW - timedelta(hours=2)).isoformat()},
		)
		with (
			patch.object(rebuild, "writer_lock"),
			patch.object(state, "begin_write", return_value=row),
			patch.object(rebuild, "_slot_holders", return_value=[]),
			patch.object(bench_slots, "available", side_effect=[False, True]),
			patch.object(jobs, "chain_job_status", return_value=None),
			patch.object(jobs, "enqueue_rebuild_slice") as enqueue,
		):
			self.tick(_FIRST)
			enqueue.assert_not_called()
			self.tick(_FIRST)
			enqueue.assert_called_once_with(_FIRST, 2, slice_seq=0)

	def test_tick_checks_duck_backlog_and_renews_queued_slot(self):
		self.add_row(_FIRST, duck_build_status="verifying", duck_build_id="build")
		with (
			patch.object(duck_jobs, "pending_build_job_id", return_value="pending"),
			patch("jarvis.payment_calendar.duck.gate.stopped", return_value=False),
			patch.object(jobs, "check_backlog") as backlog,
			patch.object(jobs, "chain_job_status", return_value="queued"),
			patch.object(bench_slots, "renew") as renew,
		):
			self.tick(_FIRST)
		backlog.assert_called_once_with("pending", _FIRST)
		renew.assert_called_once_with(_FIRST, "duck")

	def test_tick_renews_duck_slot_when_queue_status_is_unknown(self):
		self.add_row(_FIRST, duck_build_status="verifying", duck_build_id="build")
		with (
			patch.object(duck_jobs, "pending_build_job_id", return_value="pending"),
			patch.object(schedule.duck_gate, "stopped", return_value=False),
			patch.object(jobs, "check_backlog"),
			patch.object(jobs, "chain_job_status", return_value=jobs.UNKNOWN),
			patch.object(bench_slots, "renew") as renew,
		):
			self.tick(_FIRST)
		renew.assert_called_once_with(_FIRST, "duck")

	def test_tick_reports_recent_bench_park_count(self):
		row = self.add_row(
			_FIRST,
			building_version=2,
			rebuild_checkpoint={"parked_at": (_NOW - timedelta(hours=2)).isoformat()},
		)
		self.tick_rows.return_value = [(_FIRST, True)]
		schedule._bench_park_count.return_value = 3
		with patch.object(rebuild, "resume_parked"):
			schedule.pcal_tick()
		schedule._bench_park_count.assert_called_once_with(1)
		rebuild.check_waiting.assert_called_once_with(row, now=_NOW, bench_park_count=3)

	def test_bench_park_count_uses_one_shared_hash(self):
		cache = Mock()
		cache.make_key.side_effect = lambda key, **_: key
		cache.scan_iter.return_value = iter(())
		redis = cache.pipeline.return_value
		redis.execute.return_value = [1, True, [b"3440:2", b"3000:3", b"2000:7"]]
		with patch.object(frappe, "cache", cache), patch.object(schedule, "time", return_value=2000):
			self.assertEqual(self.bench_park_count(2), 5)
		cache.scan_iter.assert_not_called()
		cache.make_key.assert_called_once_with("jarvis:pcal2:bench_parked", shared=True)
		self.assertEqual(
			redis.method_calls,
			[
				call.hset("jarvis:pcal2:bench_parked", sha256(b"test_jarvis").hexdigest(), "3440:2"),
				call.expire("jarvis:pcal2:bench_parked", 24 * 60),
				call.hvals("jarvis:pcal2:bench_parked"),
				call.execute(),
			],
		)

	def test_tick_missing_table_logs_and_returns(self):
		self.tick_rows.side_effect = RuntimeError(1146, "Missing index table")
		schedule.pcal_tick()
		self.log.assert_called_once()
		self.assertEqual(self.log.call_args.kwargs["title"], "jarvis.payment_calendar.schedule_tick")
		self.assertNotIn("Missing index table", repr(self.log.call_args))
		self.flush.assert_called_once_with()

	def test_tick_reason_rebuild_after_format_change(self):
		self.add_row(_FIRST, index_format="old-format", last_rebuild_at=_NOW - timedelta(days=40))
		with patch.object(rebuild, "start_if_needed", return_value=2) as start:
			self.tick(_FIRST)
		start.assert_called_once_with(_FIRST)
		self.periodic.assert_not_called()

	def test_periodic_rebuild_due_with_company_jitter(self):
		span = int(timedelta(days=7).total_seconds())
		jitter = timedelta(seconds=int(sha256(f"test_jarvis{_FIRST}".encode()).hexdigest(), 16) % span)
		due = _NOW - timedelta(days=28) - jitter
		row = self.add_row(_FIRST, last_rebuild_at=due)
		self.tick(_FIRST)
		self.periodic.assert_not_called()
		row.last_rebuild_at = due - timedelta(seconds=1)
		self.tick(_FIRST)
		self.periodic.assert_called_once_with(_FIRST, "periodic")

	def test_periodic_one_start_per_tick(self):
		for company in (_FIRST, _SECOND):
			self.add_row(company, last_rebuild_at=_NOW - timedelta(days=40))
		self.tick(_FIRST, _SECOND)
		self.periodic.assert_called_once_with(_FIRST, "periodic")

	def test_tick_stops_at_budget_and_resumes_oldest_first(self):
		self.add_row(_FIRST, last_opened=_NOW - timedelta(minutes=25))
		self.add_row(_SECOND)
		clock = Mock(return_value=0)
		self.delta.side_effect = lambda _: setattr(clock, "return_value", 60) or True
		with patch.object(schedule, "monotonic", clock):
			self.tick(_FIRST, _SECOND)
		self.assertEqual(self.get_state.call_args_list, [call(_FIRST)])
		self.delta.side_effect = None
		self.get_state.reset_mock()
		self.tick(_FIRST, _SECOND)
		self.assertEqual(self.get_state.call_args_list, [call(_FIRST), call(_SECOND)])

	def test_tick_dispatches_collected_reconciles_after_scan_cutoff(self):
		self.add_row(_FIRST, last_full_reconcile_at=_NOW - timedelta(days=2))
		self.add_row(_SECOND)
		clock = Mock(return_value=0)

		def push_to_scan_cutoff(_company):
			clock.return_value = constants.TICK_BUDGET_S * 0.8
			return True

		self.delta.side_effect = push_to_scan_cutoff
		with patch.object(schedule, "monotonic", clock):
			self.tick(_FIRST, _SECOND)
		self.get_state.assert_called_once_with(_FIRST)
		self.reconcile.assert_called_once_with(_FIRST, True)

	def test_tick_purges_and_skips_a_row_for_a_missing_company(self):
		self.add_row(_FIRST, building_version=2)
		self.add_row(_SECOND)
		state.company_exists.side_effect = lambda company: company == _SECOND
		with (
			patch.object(purge, "purge_in_transaction") as remove,
			patch.object(rebuild, "resume_if_dead") as resume,
		):
			self.tick(_FIRST, _SECOND)
		remove.assert_called_once_with(_FIRST, recheck=None, blank_sample=True)  # the company is gone
		self.db.commit.assert_called_once_with()
		resume.assert_not_called()
		self.delta.assert_called_once_with(_SECOND)

	def test_tick_one_company_error_logs_without_name(self):
		second = self.add_row(_SECOND)
		self.get_state.side_effect = [RuntimeError(_FIRST), second]
		self.tick(_FIRST, _SECOND)
		self.delta.assert_called_once_with(_SECOND)
		self.log.assert_called_once()
		self.assertEqual(self.log.call_args.kwargs["title"], "jarvis.payment_calendar.schedule_visit")
		self.assertTrue(self.log.call_args.kwargs["defer_insert"])
		self.assertNotIn(_FIRST, repr(self.log.call_args))
		self.assertGreaterEqual(self.db.rollback.call_count, 3)
		self.flush.assert_called_once_with()
		self.line.assert_called_once()
		self.assertEqual(self.line.call_args.args[:2], ("schedule_tick", ""))

	def test_scheduled_errors_log_one_row_and_traceback_per_operation_and_class(self):
		seen = set()

		def claim(key, _token, ttl):
			self.assertEqual(ttl, 86_400)
			if key in seen:
				return False
			seen.add(key)
			return True

		jobs.redis_slots.claim.side_effect = claim
		cache = Mock()
		cache.make_key.side_effect = lambda key: key
		with patch.object(frappe, "cache", cache):
			for operation, error in (
				("schedule_visit", RuntimeError),
				("schedule_visit", RuntimeError),
				("schedule_visit", ValueError),
				("schedule_reconcile", RuntimeError),
			):
				schedule._run(operation, Mock(side_effect=error(_FIRST)))
		self.assertEqual(
			[
				(entry.kwargs["title"], entry.kwargs["message"].split()[-1])
				for entry in self.log.call_args_list
			],
			[
				("jarvis.payment_calendar.schedule_visit", "RuntimeError"),
				("jarvis.payment_calendar.schedule_visit", "ValueError"),
				("jarvis.payment_calendar.schedule_reconcile", "RuntimeError"),
			],
		)
		self.assertNotIn(_FIRST, repr(self.log.call_args_list))
		first, repeated, other_class, other_operation = self.logger.warning.call_args_list
		self.assertEqual(repeated, call("pcal2 %s failed class=%s", "schedule_visit", "RuntimeError"))
		for entry in (first, other_class, other_operation):
			exc_info = entry.kwargs["exc_info"]
			self.assertIsNotNone(exc_info[2])
			trace = logging.Formatter().formatException(exc_info)
			self.assertIn("Traceback", trace)
			self.assertNotIn(_FIRST, trace)

	def test_reconcile_enqueue_has_its_own_error_log_operation(self):
		self.add_row(_FIRST, last_full_reconcile_at=_NOW - timedelta(days=2))
		self.reconcile.side_effect = RuntimeError(_FIRST)
		self.tick(_FIRST)
		self.assertEqual(self.log.call_args.kwargs["title"], "jarvis.payment_calendar.schedule_reconcile")

	def test_tick_catches_up_after_missed_runs(self):
		first = self.add_row(
			_FIRST, last_rebuild_at=_NOW - timedelta(days=37), last_full_reconcile_at=_NOW - timedelta(days=2)
		)
		failed = self.add_row(
			_SECOND,
			last_opened=_NOW - timedelta(days=8),
			building_version=2,
			last_rebuild_outcome="failed",
			error_code="ResumeCap",
		)
		with patch.object(rebuild, "retry_failed") as retry:
			self.tick(_SECOND, _FIRST)
		retry.assert_called_once_with(_SECOND, failed)
		self.delta.assert_called_once_with(_FIRST)
		self.reconcile.assert_called_once_with(_FIRST, True)
		self.periodic.assert_called_once_with(_FIRST, "periodic")
		first.last_full_reconcile_at = first.last_rebuild_at = _NOW
		self.reconcile.reset_mock()
		self.periodic.reset_mock()
		self.tick(_FIRST)
		self.reconcile.assert_not_called()
		self.periodic.assert_not_called()

	def test_daily_uses_retention_cutoff_and_sweeps_orphans(self):
		with (
			patch.object(purge, "retention_drop") as retention,
			patch.object(purge, "drop_old_summaries") as summaries,
			patch.object(rebuild_flip, "sweep_orphans") as sweep,
			patch.object(schedule, "_requeue_janitors") as janitors,
		):
			schedule.pcal_daily()
		retention.assert_called_once_with(_NOW - timedelta(days=45))
		summaries.assert_called_once_with()
		sweep.assert_called_once_with()
		janitors.assert_called_once_with()

	def test_daily_has_distinct_error_log_operations(self):
		with (
			patch.object(purge, "retention_drop", side_effect=RuntimeError(_FIRST)),
			patch.object(purge, "drop_old_summaries", side_effect=RuntimeError(_SECOND)),
			patch.object(rebuild_flip, "sweep_orphans", side_effect=RuntimeError(_SECOND)),
			patch.object(schedule, "_requeue_janitors", side_effect=RuntimeError(_FIRST)),
		):
			schedule.pcal_daily()
		self.assertEqual(
			[entry.kwargs["title"] for entry in self.log.call_args_list],
			[
				"jarvis.payment_calendar.schedule_retention",
				"jarvis.payment_calendar.schedule_summaries",
				"jarvis.payment_calendar.schedule_orphans",
				"jarvis.payment_calendar.schedule_janitors",
			],
		)

	def daily_janitors(self, companies, *, maintenance=(False,)):
		"""Run `pcal_daily`; `companies` are the ones with rows in a dead build; `maintenance` is the check sequence."""
		with (
			patch.object(purge, "retention_drop"),
			patch.object(purge, "drop_old_summaries"),
			patch.object(rebuild_flip, "sweep_orphans"),
			patch.object(rebuild_flip, "companies_with_orphaned_builds", return_value=companies) as listing,
			patch.object(switches, "maintenance_on", side_effect=list(maintenance)),
			patch.object(jobs, "enqueue_janitor") as enqueue,
		):
			schedule.pcal_daily()
		return enqueue, listing

	def test_daily_requeues_janitor_for_each_company_with_dead_build_rows(self):
		enqueue, _ = self.daily_janitors([_FIRST, _SECOND], maintenance=(False,) * 3)
		self.assertEqual(enqueue.call_args_list, [call(_FIRST), call(_SECOND)])

	def test_daily_queues_no_janitor_when_no_company_has_dead_build_rows(self):
		enqueue, _ = self.daily_janitors([])
		enqueue.assert_not_called()

	def test_daily_queues_no_janitor_in_maintenance(self):
		enqueue, listing = self.daily_janitors([_FIRST], maintenance=(True,))
		enqueue.assert_not_called()
		listing.assert_not_called()

	def test_daily_stops_requeuing_when_maintenance_starts_midway(self):
		enqueue, _ = self.daily_janitors([_FIRST, _SECOND], maintenance=(False, False, True))
		self.assertEqual(enqueue.call_args_list, [call(_FIRST)])

	def test_daily_returns_the_orphan_sweep_result(self):
		with (
			patch.object(purge, "retention_drop"),
			patch.object(purge, "drop_old_summaries"),
			patch.object(rebuild_flip, "sweep_orphans", return_value=7),
			patch.object(schedule, "_requeue_janitors"),
		):
			self.assertEqual(schedule.pcal_daily(), 7)

	def test_stop_key_values(self):
		for value, expected in ((0, True), ("0", True), ("garbage", False)):
			with (
				self.subTest(value=value),
				patch.object(constants, "TRIGGERS_ENABLED", True),
				patch.object(frappe, "get_site_config", return_value={constants.STOP_KEY: value}),
				self.patch_local("site_path", None),
				self.patch_local("flags", frappe._dict()),
			):
				self.assertEqual(switches.gate_state(), (expected, "ok" if expected else "key"))

	def test_queued_first_fill_obeys_the_job_gate(self):
		self.add_row(_FIRST, build_version=0)
		self.allowed.return_value = False
		self.assertEqual(triggers.first_fill(_FIRST), "stopped")
		self.get_state.assert_not_called()
		self.periodic.assert_not_called()

	def test_alert_thresholds_cover_v16_cadence(self):
		tick_gap = timedelta(minutes=8, seconds=constants.TICK_BUDGET_S)
		build_gap = constants.REBUILD_EVERY + constants.REBUILD_JITTER + tick_gap
		for threshold, gap in (
			(constants.SCHEDULER_DOWN["delta"], tick_gap + timedelta(seconds=DELTA_SLICE_S)),
			(constants.SCHEDULER_DOWN["reconcile"], tick_gap + timedelta(seconds=jobs.DEFAULT_TIMEOUT_S)),
			(constants.SCHEDULER_DOWN["rebuild"], build_gap + timedelta(seconds=REBUILD_SLICE_S)),
			(constants.BACKLOG_AFTER, tick_gap),
			(constants.REFRESH_OVERDUE, timedelta(minutes=12, seconds=constants.WARM_SLICE_S)),
		):
			with self.subTest(threshold=threshold, gap=gap):
				self.assertGreaterEqual(threshold, gap)

	def test_health_has_no_names(self):
		stamp = datetime.now(timezone.utc) - timedelta(minutes=20)
		queue = Mock(count=2)
		queue.get_job_ids.return_value = [_FIRST]
		queued = [SimpleNamespace(enqueued_at=stamp - timedelta(minutes=10))]
		self.index_health.return_value = (
			{"ready": 1, "building": 2, "parked": 3, "failed": 4},
			_NOW - timedelta(minutes=5),
		)
		self.db.sql.side_effect = [
			[(7, 1, 2)],
			[("jarvis.payment_calendar.v2.schedule.pcal_tick", _NOW)],
		]
		with (
			patch.object(schedule, "get_queue", return_value=queue),
			patch.object(schedule.Job, "fetch_many", return_value=queued) as fetch,
		):
			report = schedule.health()
		self.index_health.assert_called_once_with(_NOW - timedelta(days=7))
		self.assertEqual(report["index_state"], {"ready": 1, "building": 2, "parked": 3, "failed": 4})
		self.assertEqual(report["oldest_delta_age_s"], 300)
		self.assertEqual(report["error_log_last_hour"], 7)
		self.assertEqual(report["alerts_last_hour"], {"slot_wait": 1, "queue_backlog": 2})
		self.assertEqual(set(report["queues"]), {"default", "long"})
		self.assertEqual(report["queues"]["long"]["length"], 2)
		self.assertGreaterEqual(report["queues"]["long"]["oldest_age_s"], 1800)
		self.assertEqual(queue.get_job_ids.call_args_list, [call(offset=0, length=1)] * 2)
		self.assertEqual(fetch.call_args_list, [call([_FIRST], connection=queue.connection)] * 2)
		self.assertEqual(len(report["last_execution"]), 7)
		self.assertEqual(report["last_execution"]["pcal_tick"], _NOW)
		self.assertNotIn(_FIRST, repr(report))
		self.assertNotIn(_SECOND, repr(report))
		self.db.commit.assert_not_called()
		self.flush.assert_not_called()

	def test_health_empty_site_with_and_without_index_state_table(self):
		for table_exists in (True, False):
			with self.subTest(table_exists=table_exists):
				self.db.table_exists.return_value = table_exists
				self.db.table_exists.reset_mock()
				self.index_health.reset_mock()
				self.db.sql.side_effect = [[(0, 0, 0)], []]
				queue = Mock(count=0)
				if not table_exists:
					self.index_health.side_effect = AssertionError("Index State table is missing")
				with patch.object(schedule, "get_queue", return_value=queue):
					report = schedule.health()
				self.assertEqual(self.db.table_exists.call_args_list[0], call(DOCTYPE_STATE))
				self.assertEqual(report["index_state"], {"ready": 0, "building": 0, "parked": 0, "failed": 0})
				self.assertIsNone(report["oldest_delta_age_s"])
				self.assertEqual(report["queues"]["long"], {"length": 0, "oldest_age_s": None})
				queue.get_job_ids.assert_not_called()
				self.assertEqual(self.index_health.call_count, int(table_exists))

	def test_health_selector_report(self):
		"""`health()["open_selector"]`: the key mode and company counts (on, fell_back, held); a missing table reads as zeros."""
		report = {"on": 2, "fell_back": 1, "failed": 1, "held": 3}
		for missing in (None, DOCTYPE_STATE, DOCTYPE_BUILD_SUMMARY):
			with (
				self.subTest(missing=missing),
				patch.object(switches, "open_selector_mode", return_value="on"),
			):
				self.counts.reset_mock()
				self.counts.return_value = dict(report)
				self.db.table_exists.side_effect = lambda doctype, missing=missing: doctype != missing
				self.db.sql.side_effect = [[(0, 0, 0)], []]
				with patch.object(schedule, "get_queue", return_value=Mock(count=0)):
					found = schedule.health()["open_selector"]
				if missing is None:
					self.assertEqual(found, {"mode": "on", **report})
					self.counts.assert_called_once_with()
				else:
					self.assertEqual(found, {"mode": "on", **_SELECTOR_IDLE})
					self.counts.assert_not_called()

	def test_health_names_an_unreadable_key(self):
		self.db.sql.side_effect = [[(0, 0, 0)], []]
		with (
			patch.object(switches, "open_selector_mode", return_value=None),
			patch.object(schedule, "get_queue", return_value=Mock(count=0)),
		):
			self.assertEqual(schedule.health()["open_selector"]["mode"], "unreadable")

	def test_health_survives_an_unreadable_selector_report(self):
		"""m3: a report that cannot be read leaves the health check up: zeros, and a log line of the class only."""
		self.db.table_exists.return_value = True
		self.db.sql.side_effect = [[(0, 0, 0)], []]
		self.counts.side_effect = ValueError(f"Table 'tab{_FIRST}' doesn't exist")
		with (
			patch.object(schedule, "get_queue", return_value=Mock(count=0)),
			patch.object(
				schedule.guard, "may_have_rolled_back", return_value=False
			),  # `frappe.db` is a mock here
			patch.object(frappe, "logger") as logger,
		):
			report = schedule.health()
		self.assertEqual(
			{key: value for key, value in report["open_selector"].items() if key != "mode"}, _SELECTOR_IDLE
		)
		logged = " ".join(str(entry) for entry in logger.mock_calls)
		self.assertIn("ValueError", logged)
		self.assertNotIn(_FIRST, logged)

	def test_health_selector_report_deadline_propagates(self):
		self.db.table_exists.return_value = True
		self.db.sql.side_effect = [[(0, 0, 0)], []]
		self.counts.side_effect = TimeoutError
		with patch.object(schedule, "get_queue", return_value=Mock(count=0)), self.assertRaises(TimeoutError):
			schedule.health()

	def test_health_reports_gate_reason(self):
		for flag, stop, in_test, ci, allowed, reason in (
			(False, False, False, False, False, "flag"),
			(True, True, False, False, False, "key"),
			(True, False, True, False, False, "in_test"),
			(True, False, False, True, False, "in_test"),
			(True, False, False, False, True, "ok"),
		):
			with (
				self.subTest(reason=reason, ci=ci),
				patch.object(constants, "TRIGGERS_ENABLED", flag),
				patch.object(frappe, "get_site_config", return_value={constants.STOP_KEY: stop}),
				self.patch_local("flags", frappe._dict(in_test=in_test)),
				patch.dict(os.environ, {"CI": "1"} if ci else {}, clear=True),
				patch.object(schedule, "get_queue", return_value=Mock(count=0)),
			):
				self.db.sql.side_effect = [[(0, 0, 0)], []]
				report = schedule.health()
				self.assertIs(report["jobs_allowed"], allowed)
				self.assertEqual(report["gate_reason"], reason)
				self.assertIs(report["ci_env"], ci)
