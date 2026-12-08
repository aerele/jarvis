# PLAN-QUESTION: B9 leaves some helper arguments open. Use the resolved snapshot for side state,
# the site-local clock for timestamps, and a month/basis pair for the refresh timer.
# PLAN-QUESTION: With no saved or computed timestamp, return a null stamp.
# PLAN-QUESTION: B2 excludes calendar.py. Read the Book Month generation in
# refresh_overdue on the calendar request's database connection.
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from pymysql.err import InterfaceError, InternalError, OperationalError, ProgrammingError
from redis.exceptions import ConnectionError as RedisConnectionError
from rq.job import JobStatus

from jarvis.payment_calendar import v2
from jarvis.payment_calendar.open_index import jobs as index_jobs
from jarvis.payment_calendar.open_index import keys as index_keys
from jarvis.payment_calendar.open_index import metrics, state
from jarvis.payment_calendar.open_index.constants import RECONCILE_INTERVAL
from jarvis.payment_calendar.v2 import constants, keys, states, switches
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.payment_calendar.v2.open_reads import OpenSnapshot
from jarvis.payment_calendar.v2.updating import TooLarge, UpdatingSet
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site

_NOW = datetime(2026, 12, 6, 12)
_MONTH = date(2026, 12, 1)
_COMPANY = "_JPC2_b9000001"
_EMPTY_UPDATING = UpdatingSet(frozenset(), frozenset(), None, False)
_COMPUTE = (_COMPANY, "due", "2026-12", "due")


class TestRefreshTimerRedis(TestCase):
	def test_old_ready_poll_cannot_clear_new_refresh_timer(self):
		require_calendar_test_site()
		company = f"_JPC2_{uuid4().hex}"
		key = ("2026-12", "due")
		redis_key = index_keys.key(company, "refresh-since", *key)
		self.addCleanup(frappe.cache.delete, redis_key)

		def read_old_generation(*_args):
			# The new poll sets its timer while the ready poll still sees generation 4.
			with patch.object(frappe.db, "sql", return_value=[(5,)]):
				self.assertFalse(states.refresh_overdue(company, key, True, now=_NOW))
			return [(4,)]

		with patch.object(frappe.db, "sql", side_effect=read_old_generation):
			self.assertFalse(states.refresh_overdue(company, key, False, now=_NOW))
		self.assertEqual(frappe.cache.get(redis_key), f"5|{_NOW.isoformat()}".encode())
		with patch.object(frappe.db, "sql", return_value=[(5,)]):
			self.assertFalse(states.refresh_overdue(company, key, False, now=_NOW))
		self.assertIsNone(frappe.cache.get(redis_key))


class TestPcalV2States(TestCase):
	def setUp(self):
		# Use isolated Redis and alert mocks. No site state is written.
		metrics._reset_queue()
		self.addCleanup(metrics._reset_queue)
		self.cache = Mock()
		self.cache.make_key.side_effect = lambda key: f"test|{key}".encode()
		self.start_patch(patch.object(frappe, "cache", self.cache))
		self.alert = self.start_patch(patch.object(metrics, "queue_alert"))
		self.status = self.start_patch(patch.object(states, "get_job_status", return_value=None))
		self.enterContext(switches.triggers_on_in_test(False))

	def test_preparing_each_condition(self):
		self.start_patch(patch.object(frappe, "__version__", "16.0.0"))
		grace = RECONCILE_INTERVAL + timedelta(minutes=11)
		cases = (
			(None, _EMPTY_UPDATING),
			(self.row(build_version=0), _EMPTY_UPDATING),
			(self.row(last_reconcile_at=None), _EMPTY_UPDATING),
			(self.row(last_reconcile_at=_NOW - grace - timedelta(seconds=1)), _EMPTY_UPDATING),
			(self.row(), None),
			(self.row(), TooLarge(_NOW)),
		)
		for index, (row, updating) in enumerate(cases):
			with self.subTest(case=index):
				answer = states.overview_state(row, _NOW, updating=updating)
				self.assertEqual(answer.state, "preparing")
				self.assertEqual(answer.job["retry_after_ms"], 2000)
		boundary = self.row(last_reconcile_at=_NOW - grace)
		self.assertEqual(states.overview_state(boundary, _NOW, updating=_EMPTY_UPDATING).state, "ready")

	def test_empty_side_ready(self):
		snap = self.snap(self.row(window_set=1, lmin_payable=1, lmax_payable=0))
		check = Mock(return_value=True)
		with patch.object(v2, "due_book", SimpleNamespace(side_is_empty=check), create=True):
			answer = states.calendar_state(snap, "Payable", "2026-12", _NOW, stale=True)
			self.assertEqual(states.empty_side_state(snap, "Payable"), "ready")
		check.assert_called_with(snap.state, "Payable", snap)
		self.assertEqual(answer.state, "ready")
		self.assertTrue(answer.is_empty)
		self.assertIsNone(answer.job)

	def test_waiting_when_queued(self):
		self.status.return_value = JobStatus.QUEUED
		row = self.row(build_version=0, building_version=9, building_heartbeat=_NOW - timedelta(hours=1))
		answer = states.overview_state(row, _NOW, updating=_EMPTY_UPDATING)
		self.assertEqual(answer.job, {"progress": None, "queued": True, "retry_after_ms": 5000})
		self.assertRegex(self.status.call_args.args[0], r"^pcal2:rebuild:[0-9a-f]{16}:9$")
		self.alert.assert_not_called()

	def test_progress_queued_continuation_shows_waiting_no_alert(self):
		self.status.return_value = JobStatus.QUEUED
		row = self.row(
			build_version=0,
			building_version=9,
			building_heartbeat=_NOW - timedelta(minutes=10),
			rebuild_checkpoint={"slice_seq": 2},
		)
		answer = states.overview_state(row, _NOW, updating=_EMPTY_UPDATING)
		self.assertEqual(answer.job, {"progress": None, "queued": True, "retry_after_ms": 5000})
		self.assertRegex(self.status.call_args.args[0], r"^pcal2:rebuild:[0-9a-f]{16}:9:2$")
		self.alert.assert_not_called()

	def test_progress_from_rebuild_progress_api(self):
		row = self.row(build_version=0, building_version=9, building_heartbeat=_NOW)
		with patch.object(
			states.rebuild, "progress", return_value={"phase": "invoices", "done": 21, "total": 50}
		) as progress:
			answer = states.overview_state(row, _NOW, updating=_EMPTY_UPDATING)
		progress.assert_called_once_with(row)
		self.assertEqual(answer.job, {"progress": 42, "queued": False, "retry_after_ms": 2000})

	def test_rebuild_waiting_uses_shared_chain_status(self):
		self.status.return_value = index_jobs.UNKNOWN
		row = self.row(build_version=0, building_version=9, building_heartbeat=_NOW)
		with patch.object(index_jobs, "ACTIVE_CHAIN_STATUSES", frozenset({index_jobs.QUEUED})):
			answer = states.overview_state(row, _NOW, updating=_EMPTY_UPDATING)
		self.assertFalse(answer.job["queued"])

	def test_no_progress_5min_unavailable_alert(self):
		row = self.row(build_version=0, building_version=9, building_heartbeat=_NOW)
		self.status.return_value = JobStatus.STARTED
		states.overview_state(row, _NOW + timedelta(minutes=4, seconds=59), updating=_EMPTY_UPDATING)
		self.alert.assert_not_called()
		with self.assertRaises(TemporarilyUnavailable):
			states.overview_state(row, _NOW + timedelta(minutes=5), updating=_EMPTY_UPDATING)
		self.assertEqual(self.alert.call_args.args[:2], ("no_progress", _COMPANY))
		self.alert.reset_mock()
		self.cache.eval.return_value = (_NOW - timedelta(minutes=5)).isoformat().encode()
		with self.assertRaises(TemporarilyUnavailable):
			states.check_progress(_COMPANY, _NOW, job_id="compute-id", progress=42)
		self.assertEqual(self.alert.call_args.args[:2], ("no_progress", _COMPANY))

	def test_refreshing_updating_month(self):
		updates = UpdatingSet(frozenset(), frozenset({_MONTH, date(2027, 2, 1)}), None, False)
		snap = self.snap(updating=updates)
		for ym in ("2026-12", "2027-02"):
			with self.subTest(ym=ym):
				self.assertEqual(states.calendar_state(snap, "Payable", ym, _NOW).state, "refreshing")
		self.assertEqual(states.calendar_state(snap, "Payable", "2027-01", _NOW).state, "ready")
		for flags in ({"calculating": True}, {"window_known": False}):
			with self.subTest(flags=flags):
				self.assertEqual(
					states.calendar_state(snap, "Payable", "2026-12", _NOW, **flags).state, "calculating"
				)

	def test_refreshing_stale_delta_per_major(self):
		for major, minutes in (("15", 8), ("16", 11)):
			with self.subTest(major=major), patch.object(frappe, "__version__", f"{major}.0.0"):
				at_limit = self.snap(self.row(last_delta_at=_NOW - timedelta(minutes=minutes)))
				old = self.snap(self.row(last_delta_at=at_limit.state.last_delta_at - timedelta(seconds=1)))
				self.assertEqual(states.calendar_state(at_limit, "Payable", "2026-12", _NOW).state, "ready")
				self.assertEqual(states.calendar_state(old, "Payable", "2026-12", _NOW).state, "refreshing")

	def test_refreshing_null_last_delta(self):
		snap = self.snap(self.row(last_delta_at=None))
		self.assertEqual(states.calendar_state(snap, "Payable", "2026-12", _NOW).state, "refreshing")
		self.assertEqual(
			states.calendar_state(self.snap(), "Payable", "2026-12", _NOW, stale=True).state, "refreshing"
		)

	def test_compute_failure_backoff_unavailable_alert_once(self):
		# Test real request-level deduplication. The shared alert layer owns the one-day window.
		self.alert.side_effect = self.original_alert
		fail_key = keys.compute_fail_key(*_COMPUTE)
		self.cache.get.side_effect = [b"1", b"1", None, RedisConnectionError()]
		self.assertTrue(states.compute_failed(*_COMPUTE))
		self.assertTrue(states.compute_failed(*_COMPUTE))
		self.assertEqual(self.cache.get.call_args.args, (fail_key,))
		self.assertFalse(states.compute_failed(*_COMPUTE))
		with self.assertRaises(TemporarilyUnavailable):
			states.compute_failed(*_COMPUTE)
		self.assertEqual([kind for kind, _ in metrics._queue()], ["compute_failed"])
		with (
			patch.object(metrics.read_log, "window_open", side_effect=[True, False]),
			patch.object(metrics.read_log, "close_window") as close,
			patch.object(frappe, "db", Mock()),
			patch.object(frappe, "log_error") as log,
		):
			metrics.flush_alerts()
			self.cache.get.side_effect = None
			self.cache.get.return_value = b"1"
			self.assertTrue(states.compute_failed(*_COMPUTE))
			metrics.flush_alerts()
		log.assert_called_once()
		self.assertEqual(log.call_args.kwargs["title"], "jarvis.payment_calendar.compute_failed")
		self.assertNotIn(_COMPANY, log.call_args.kwargs["message"])
		self.assertEqual(close.call_args.args[-1], 86_400)

	def test_compute_backoff_grows_across_failures(self):
		count_key = keys.compute_fail_count_key(*_COMPUTE)
		fail_key = keys.compute_fail_key(*_COMPUTE)
		self.cache.eval.side_effect = (60, 120, 240, 480, 900, 900)
		for delay in (60, 120, 240, 480, 900, 900):
			self.assertEqual(states.record_compute_failure(*_COMPUTE), delay)
		self.assertEqual(self.cache.eval.call_count, 6)
		for call in self.cache.eval.call_args_list:
			self.assertEqual(call.args[1:], (2, count_key, fail_key, 86_400, 60, 120, 240, 480, 900))
		states.clear_compute_failure(*_COMPUTE)
		self.cache.delete.assert_called_once_with(fail_key, count_key)

	def test_empty_side_after_first_invoice_calculating(self):
		snap = self.snap(
			self.row(
				window_set=1, lmin_payable=1, lmax_payable=0, building_version=9, building_heartbeat=_NOW
			)
		)
		check = Mock(return_value=False)
		with patch.object(v2, "due_book", SimpleNamespace(side_is_empty=check), create=True):
			answer = states.calendar_state(snap, "Payable", "2026-12", _NOW)
		check.assert_called_once_with(snap.state, "Payable", snap)
		self.assertEqual(answer.state, "calculating")
		self.assertFalse(answer.is_empty)
		self.assertIsNotNone(answer.job)

	def test_old_refresh_timer_is_restarted(self):
		old = (_NOW - timedelta(days=2)).isoformat()
		with patch.object(frappe.db, "sql", return_value=[]):
			for value in (old, f"0|{old}"):
				with self.subTest(value=value):
					self.cache.get.return_value = value.encode()
					self.cache.eval.reset_mock()
					self.assertFalse(states.refresh_overdue(_COMPANY, ("2026-12", "due"), True, now=_NOW))
					self.cache.eval.assert_called_once()
		self.alert.assert_not_called()

	def test_refresh_overdue_server_flag(self):
		key = ("2026-12", "due")
		self.cache.get.return_value = f"0|{_NOW.isoformat()}".encode()
		for minutes, seconds, expected in ((0, 0, False), (15, 0, False), (15, 1, True)):
			with (
				self.subTest(minutes=minutes, seconds=seconds),
				patch.object(frappe.db, "sql", return_value=[]),
			):
				self.assertEqual(
					states.refresh_overdue(
						_COMPANY, key, True, now=_NOW + timedelta(minutes=minutes, seconds=seconds)
					),
					expected,
				)
		redis_key = self.cache.get.call_args.args[0]
		self.assertTrue(redis_key.startswith(keys.company_prefix(_COMPANY) + ":"))
		self.assertEqual(
			self.cache.set.call_args.kwargs,
			{"nx": True, "ex": 3600},
		)
		self.alert.assert_called_once_with("refresh_overdue", _COMPANY, "month_refresh_overdue")
		with patch.object(frappe.db, "sql", return_value=[]):
			self.assertFalse(states.refresh_overdue(_COMPANY, key, False, now=_NOW))
		self.cache.eval.assert_called_once()
		self.assertEqual(self.cache.eval.call_args.args[1:], (1, redis_key, 0))
		self.cache.delete.assert_not_called()

	def test_refresh_overdue_generation_read_error_is_unknown(self):
		key = ("2026-12", "due")
		db = SimpleNamespace(
			OperationalError=OperationalError,
			SQLError=ProgrammingError,
			InternalError=InternalError,
			is_interface_error=lambda exc: isinstance(exc, InterfaceError),
			sql=Mock(),
		)
		with patch.object(frappe, "db", db):
			for error in (
				frappe.QueryTimeoutError(),
				frappe.QueryDeadlockError(),
				OperationalError(2013),
				ProgrammingError(1146),
				InterfaceError(0),
			):
				for refreshing in (True, False):
					with self.subTest(error=type(error), refreshing=refreshing):
						db.sql.side_effect = error
						self.assertFalse(states.refresh_overdue(_COMPANY, key, refreshing, now=_NOW))
		self.cache.set.assert_not_called()
		self.cache.eval.assert_not_called()
		self.cache.delete.assert_not_called()
		self.alert.assert_not_called()

	def test_refresh_overdue_not_false_after_generation_change(self):
		key = ("2026-12", "due")
		cache = {}

		def set_value(key, value, *, nx=False, ex):
			if not nx or key not in cache:
				cache[key] = value.encode()

		def reset(_script, _count, key, previous, value, ttl):
			if cache.get(key) == previous:
				set_value(key, value, ex=ttl)

		self.cache.set.side_effect = set_value
		self.cache.get.side_effect = cache.get
		self.cache.eval.side_effect = reset
		with patch.object(frappe.db, "sql", return_value=[(4,)]) as sql:
			self.assertFalse(states.refresh_overdue(_COMPANY, key, True, now=_NOW))
			later = _NOW + constants.REFRESH_OVERDUE + timedelta(seconds=1)
			sql.return_value = [(5,)]
			self.assertFalse(states.refresh_overdue(_COMPANY, key, True, now=later))
			sql.return_value = [(4,)]
			self.assertFalse(states.refresh_overdue(_COMPANY, key, True, now=later + timedelta(seconds=1)))
			self.alert.assert_not_called()
			sql.return_value = [(5,)]
			later += constants.REFRESH_OVERDUE + timedelta(seconds=1)
			self.assertTrue(states.refresh_overdue(_COMPANY, key, True, now=later))
		self.alert.assert_called_once_with("refresh_overdue", _COMPANY, "month_refresh_overdue")

	def test_as_of_not_today(self):
		self.assertEqual(states.as_of(None, _NOW), {"at": None, "is_today": False})
		yesterday = datetime(2026, 12, 5, 23, 55)
		row = self.row(last_delta_at=yesterday, last_rebuild_at=_NOW)
		self.assertEqual(states.as_of(row, _NOW), {"at": "2026-12-05T23:55:00", "is_today": False})
		row.last_delta_at = None
		self.assertEqual(states.as_of(row, _NOW), {"at": "2026-12-06T12:00:00", "is_today": True})
		self.assertEqual(states.as_of(row, _NOW, computed_at=yesterday)["is_today"], False)
		self.assertEqual(states.as_of(row, _NOW, live=True)["at"], "2026-12-06T12:00:00")
		utc_stamp = datetime(2026, 12, 5, 23, 55, tzinfo=timezone.utc)
		with patch.object(states, "get_system_timezone", return_value="Europe/Berlin"):
			self.assertEqual(
				states.as_of(row, _NOW, computed_at=utc_stamp),
				{"at": "2026-12-06T00:55:00", "is_today": True},
			)

	def test_scheduler_down_silent_without_triggers(self):
		last_rebuild_at = _NOW - (constants.SCHEDULER_DOWN["rebuild"] + timedelta(days=1))
		row = self.row(
			last_opened=_NOW - timedelta(minutes=1),
			last_delta_at=_NOW - timedelta(minutes=31),
			last_reconcile_at=_NOW - timedelta(hours=13),
			last_rebuild_at=last_rebuild_at,
		)
		states.overview_state(row, _NOW, updating=_EMPTY_UPDATING)
		self.alert.assert_not_called()
		with switches.triggers_on_in_test():
			for timestamp, reason in (
				("last_delta_at", "delta_overdue"),
				("last_reconcile_at", "reconcile_overdue"),
				("last_rebuild_at", "rebuild_overdue"),
			):
				with self.subTest(timestamp=timestamp):
					self.alert.reset_mock()
					states.overview_state(row, _NOW, updating=_EMPTY_UPDATING)
					self.alert.assert_called_once_with("scheduler_down", _COMPANY, reason)
					setattr(row, timestamp, _NOW)
			self.alert.reset_mock()
			row.last_opened = _NOW - timedelta(days=8)
			row.last_rebuild_at = last_rebuild_at
			states.overview_state(row, _NOW, updating=_EMPTY_UPDATING)
			self.alert.assert_not_called()

	original_alert = staticmethod(metrics.queue_alert)

	def start_patch(self, patcher):
		self.addCleanup(patcher.stop)
		return patcher.start()

	def row(self, **changes):
		return state.IndexState(
			**(
				{
					"company": _COMPANY,
					"build_version": 7,
					"building_version": 0,
					"last_reconcile_at": _NOW,
					"last_delta_at": _NOW,
					"lmin_receivable": 0,
					"lmax_receivable": 0,
				}
				| changes
			)
		)

	def snap(self, row=None, *, updating=_EMPTY_UPDATING):
		return OpenSnapshot(_COMPANY, row or self.row(), state.SeenSet(), _NOW.date(), updating)
