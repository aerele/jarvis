# PLAN-QUESTION: R1a T14 has enqueue helpers but no scheduler selectors. Use the
# design's 30-minute delta and seven-day reconcile windows to verify activity.
# PLAN-QUESTION: B15 gives no month-note key or tie order. Use a company-scoped
# history, with never-viewed months first and ties in calendar order.
# PLAN-QUESTION: Concurrent INSERT IGNORE calls can wait for the winning
# transaction. Check that the loser gets no lock-timeout error.
"""Page-open triggers and warm dispatcher (R1b-AC45)."""

from datetime import datetime, timedelta, timezone
from multiprocessing import get_context
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import ANY, Mock, call, patch
from uuid import uuid4

import frappe
from frappe.utils import CallbackManager, background_jobs

from jarvis.payment_calendar.duck import build as duck_build
from jarvis.payment_calendar.open_index import delta, metrics, rebuild, state
from jarvis.payment_calendar.open_index import jobs as index_jobs
from jarvis.payment_calendar.v2 import (
	book_cache,
	calendar,
	constants,
	jobs,
	keys,
	leases,
	schedule,
	switches,
	triggers,
	warm,
)
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time

_NOW = datetime(2026, 12, 6, 12)
_PREFIX = f"_JPC2_B15_{uuid4().hex}_"
_INHERITED_CONNECTIONS = []


class TestPageRecovery(TestCase):
	def setUp(self):
		self.company = f"{_PREFIX}Recovery"
		self.gate = SimpleNamespace(company=self.company)
		self.config = {}
		self.enterContext(patch.object(frappe, "get_site_config", return_value=self.config))
		self.enterContext(patch.dict(frappe.flags, in_test=True))
		self.enterContext(switches.triggers_on_in_test())
		self.enterContext(freeze_site_time(_NOW, triggers, rebuild, schedule))
		self.db = self.enterContext(
			patch.object(frappe.local, "db", Mock(), create=not hasattr(frappe.local, "db"))
		)
		self.enqueue = self.enterContext(patch.object(frappe, "enqueue", return_value=object()))
		self.enterContext(patch.object(index_jobs, "enqueue_delta"))
		self.cache = self.enterContext(patch.object(frappe, "cache"))
		self.cache.make_key.side_effect = lambda key: f"test-db|{key}".encode()
		self.memo = {}
		self.cache.execute_command.side_effect = self.redis_command

	def redis_command(self, command, key, *args):
		if command == "GET":
			return self.memo.get(key)
		if command == "EXISTS":
			return key in self.memo
		value, mode, expiry, _ = args
		self.assertEqual((command, mode, expiry), ("SET", "NX", "EX"))
		if key in self.memo:
			return False
		self.memo[key] = value
		return True

	def row(self, **fields):
		return state.IndexState(
			company=self.company,
			last_opened=_NOW,
			last_full_reconcile_at=_NOW,
			last_reconcile_at=_NOW,
			**fields,
		)

	def open_page(self, row):
		triggers.page_open(self.gate, SimpleNamespace(state=row))

	def recovery_jobs(self):
		return [
			entry.kwargs
			for entry in self.enqueue.call_args_list
			if entry.args == ("jarvis.payment_calendar.v2.schedule.recover",)
		]

	def test_page_open_dead_rebuild_enqueues_recover_once(self):
		for checkpoint in ({"slice_seq": 2}, {"parked_at": _NOW.isoformat()}):
			with (
				self.subTest(checkpoint=checkpoint),
				patch.object(index_jobs, "chain_job_status", return_value=None),
			):
				self.memo.clear()
				self.enqueue.reset_mock()
				row = self.row(
					building_version=3,
					building_heartbeat=_NOW - timedelta(hours=1),
					rebuild_checkpoint=checkpoint,
				)
				with patch.dict(frappe.flags, pcal_v2_triggers_in_test=False):
					self.open_page(row)
				self.enqueue.assert_not_called()
				self.open_page(row)
				self.open_page(row)
				self.assertEqual(len(self.recovery_jobs()), 1)
				[queued] = self.recovery_jobs()
				self.assertEqual(queued["queue"], "default")
				self.assertTrue(queued["deduplicate"])
				self.assertFalse(queued["enqueue_after_commit"])
				self.assertEqual(queued["company"], self.company)
				self.assertNotIn(self.company, queued["job_id"])
				memo_key = keys.company_prefix(self.company) + ":recover"
				self.cache.execute_command.assert_any_call("SET", memo_key, ANY, "NX", "EX", 300)
				del self.memo[memo_key]
				self.open_page(row)
				self.assertEqual(self.recovery_jobs(), [queued, queued])
		self.assertEqual(self.db.mock_calls, [])

	def test_page_open_queued_chain_no_recover(self):
		row = self.row(
			building_version=3,
			building_heartbeat=_NOW - timedelta(minutes=10),
			rebuild_checkpoint={"slice_seq": 2},
		)
		with patch.object(index_jobs, "chain_job_status", return_value="queued") as status:
			self.open_page(row)
		status.assert_called_once_with(index_jobs.rebuild_job_id(self.company, 3, 2))
		self.assertEqual(self.recovery_jobs(), [])

	def test_page_open_dead_duck_build_enqueues_recover(self):
		row = self.row(
			duck_build_status="verifying",
			duck_build_heartbeat=_NOW - timedelta(hours=1),
			duck_build_id="candidate",
		)
		with patch.object(duck_build.jobs, "pending_build_job_id", return_value="duck-continuation"):
			with patch.object(index_jobs, "chain_job_status", return_value="queued"):
				self.open_page(row)
			self.assertEqual(self.recovery_jobs(), [])
			with patch.object(index_jobs, "chain_job_status", return_value=None):
				self.open_page(row)
		self.assertEqual(len(self.recovery_jobs()), 1)

	def test_recover_job_resumes_and_recovers(self):
		row = self.row(
			building_version=3,
			duck_build_status="building",
			duck_build_heartbeat=_NOW - timedelta(hours=1),
		)
		recovery = Mock()
		with (
			patch.object(state, "get", return_value=row) as get,
			patch.object(rebuild, "resume_if_dead", recovery.resume_if_dead),
			patch.object(rebuild, "resume_parked", recovery.resume_parked),
			patch.object(duck_build, "recover_if_stale", recovery.recover_if_stale),
			patch.object(metrics, "flush_alerts") as flush,
		):
			with patch.dict(self.config, {constants.STOP_KEY: 1}):
				schedule.recover(self.company)
			get.assert_not_called()
			schedule.recover(self.company)
			get.assert_called_once_with(self.company)
			self.assertEqual(
				recovery.mock_calls,
				[
					call.resume_if_dead(self.company, row),
					call.resume_parked(self.company, row),
					call.recover_if_stale(self.company, row),
				],
			)
			flush.assert_called_once_with()
			row.duck_build_heartbeat = _NOW
			recovery.reset_mock()
			schedule.recover(self.company)
			recovery.recover_if_stale.assert_not_called()


class TestTriggers(TestCase):
	def setUp(self):
		require_calendar_test_site()
		self.company = f"{_PREFIX}{uuid4().hex[:8]}"
		self.gate = SimpleNamespace(company=self.company)
		self.enterContext(freeze_site_time(_NOW, triggers, warm, state, delta))
		stamp_ns = int(_NOW.replace(tzinfo=timezone.utc).timestamp()) * 1_000_000_000
		self.start_patch(patch.object(warm, "time_ns", return_value=stamp_ns))
		self.enterContext(switches.triggers_on_in_test())
		self.start_patch(patch.object(state, "company_exists", return_value=True))
		self.enqueue = self.start_patch(patch.object(frappe, "enqueue", return_value=object()))
		metrics._reset_queue()
		frappe.cache.delete(keys.warm_lease_key())
		self.addCleanup(self.clean)

	def start_patch(self, patcher):
		result = patcher.start()
		self.addCleanup(patcher.stop)
		return result

	def clean(self):
		frappe.db.rollback()
		frappe.db.sql(f"DELETE FROM `{state.TABLE}` WHERE name = %s", (self.company,))
		frappe.db.commit()
		_clear_company_cache(self.company)
		frappe.cache.delete(keys.warm_lease_key())
		metrics._reset_queue()

	def open_page(self, current):
		triggers.page_open(self.gate, SimpleNamespace(state=current))

	def current(self, **fields):
		return state.IndexState(
			**{
				"last_opened": _NOW,
				"last_full_reconcile_at": _NOW,
				"last_reconcile_at": _NOW,
				**fields,
			}
		)

	def test_triggers_off_no_enqueue_no_write(self):
		with (
			switches.triggers_on_in_test(False),
			patch.object(state, "create") as create,
			patch.object(frappe.db, "sql") as sql,
			patch.object(frappe.cache, "execute_command") as redis,
		):
			self.open_page(None)
			warm.note_month(self.company, "due", "2026-12")
			warm.dispatch()
		for spy in (self.enqueue, create, sql, redis):
			spy.assert_not_called()

	def test_first_fill_queued_after_commit(self):
		queue = Mock(count=0)
		with (
			patch.object(frappe, "enqueue", background_jobs.enqueue),
			patch.object(background_jobs, "get_queue", return_value=queue),
			patch.object(background_jobs, "get_job", return_value=None),
			patch.object(background_jobs, "_check_queue_size"),
		):
			self.open_page(None)
			queue.enqueue_call.assert_not_called()
			frappe.db.commit()
		requests = [entry.kwargs for entry in queue.enqueue_call.call_args_list]
		[first_fill] = [entry for entry in requests if entry["kwargs"]["method"] == jobs.FIRST_FILL_METHOD]
		[note_opened] = [entry for entry in requests if entry["kwargs"]["method"] == jobs.NOTE_OPENED_METHOD]
		self.assertIn(index_jobs.company_hash(self.company), first_fill["job_id"])
		self.assertNotIn(self.company, first_fill["job_id"])
		with patch.object(rebuild, "start_rebuild") as start:
			frappe.get_attr(first_fill["kwargs"]["method"])(**first_fill["kwargs"]["kwargs"])
		start.assert_called_once_with(self.company, reason="first_fill")
		frappe.get_attr(note_opened["kwargs"]["method"])(**note_opened["kwargs"]["kwargs"])
		self.assertEqual(state.get(self.company).last_opened, _NOW)

	def test_two_first_opens_independent_connections(self):
		context = get_context("fork")
		barrier = context.Barrier(2)
		workers = []
		for _ in range(2):
			reader, writer = context.Pipe(duplex=False)
			child = context.Process(
				target=_fork_open,
				args=(frappe.local.site, frappe.local.sites_path, self.company, barrier, writer),
			)
			self.addCleanup(child.close)
			self.addCleanup(_join_child, child)
			self.addCleanup(reader.close)
			child.start()
			writer.close()
			workers.append((child, reader))
		results = []
		for child, reader in workers:
			self.assertTrue(reader.poll(15), "The first-open race did not finish")
			results.append(reader.recv())
			child.join(5)
			self.assertEqual(child.exitcode, 0)
		self.assertCountEqual(results, [0, 1])

	def test_last_opened_written_by_job_throttled(self):
		state.create(self.company)
		self.open_page(self.current())
		self.open_page(self.current())
		[note] = [entry for entry in self.enqueue.call_args_list if entry.args == (jobs.NOTE_OPENED_METHOD,)]
		self.assertEqual(note.kwargs["queue"], "default")
		self.assertIsNone(state.get(self.company).last_opened)
		stamp = note.kwargs["opened_at"]
		triggers.note_opened(self.company, stamp)
		triggers.note_opened(self.company, stamp - timedelta(minutes=5))
		self.assertEqual(state.get(self.company).last_opened, _NOW)
		previous = frappe.db.sql("SELECT @@SESSION.innodb_lock_wait_timeout")[0][0]
		real_sql = frappe.db.sql

		def lock_timeout(query, *args, **kwargs):
			if query.startswith("UPDATE"):
				raise frappe.QueryTimeoutError
			return real_sql(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", side_effect=lock_timeout):
			triggers.note_opened(self.company, stamp)
		self.assertIsNone(frappe.cache.get(keys.last_opened_key(self.company)))
		self.assertEqual(frappe.db.sql("SELECT @@SESSION.innodb_lock_wait_timeout")[0][0], previous)

	def test_opened_company_enters_r1a_active_sets(self):
		state.create(self.company)
		triggers.note_opened(self.company, _NOW - timedelta(days=8))
		for span in (timedelta(minutes=30), timedelta(days=7)):
			self.assertNotIn(self.company, warm._active_companies(_NOW - span))
		triggers.note_opened(self.company, _NOW)
		for span in (timedelta(minutes=30), timedelta(days=7)):
			self.assertIn(self.company, warm._active_companies(_NOW - span))

	def test_idle_decision_uses_previous_last_opened(self):
		current = self.current(last_opened=_NOW - timedelta(days=8))
		with (
			patch.object(
				jobs, "enqueue_note_opened", side_effect=lambda *args: setattr(current, "last_opened", _NOW)
			),
			patch.object(index_jobs, "enqueue_reconcile") as reconcile,
			patch.object(index_jobs, "enqueue_delta") as enqueue_delta,
		):
			self.open_page(current)
		reconcile.assert_called_once_with(self.company, False)
		enqueue_delta.assert_not_called()

	def test_reconcile_first_when_due(self):
		with (
			patch.object(index_jobs, "enqueue_reconcile") as reconcile,
			patch.object(index_jobs, "enqueue_delta") as enqueue_delta,
		):
			self.open_page(self.current(last_reconcile_at=_NOW - timedelta(hours=6)))
			self.open_page(self.current(last_full_reconcile_at=_NOW - timedelta(hours=24)))
		self.assertEqual(reconcile.call_args_list, [call(self.company, False), call(self.company, True)])
		enqueue_delta.assert_not_called()

	def test_delta_once_per_60s(self):
		with (
			patch.object(index_jobs, "enqueue_delta") as enqueue_delta,
			patch.object(triggers.redis_slots, "claim", wraps=triggers.redis_slots.claim) as claim,
		):
			self.open_page(self.current())
			self.open_page(self.current())
			enqueue_delta.assert_called_once_with(self.company)
			claim.assert_any_call(keys.delta_req_key(self.company), "1", 60)
			frappe.cache.delete(keys.delta_req_key(self.company))
			self.open_page(self.current())
			self.assertEqual(enqueue_delta.call_count, 2)

	def test_dispatch_rotates_one_month_per_company(self):
		second = f"{self.company}_peer"
		self.addCleanup(_clear_company_cache, second)
		warm.note_month(self.company, "due", "2026-12")
		warm.note_month(second, "posting", "2026-07")
		with (
			patch.object(warm, "_active_companies", return_value=[self.company, second]),
			patch.object(warm, "state") as index_state,
			patch.object(book_cache, "lookup", return_value=book_cache.Miss()),
			patch.object(calendar, "compute_month") as compute,
		):
			index_state.get.return_value = SimpleNamespace(build_version=1, cache_token="token")
			warm.dispatch()
		months = [(entry.args[0], entry.args[2]) for entry in compute.call_args_list]
		self.assertEqual(
			months[::2],
			[
				(self.company, "2026-11"),
				(second, "2026-11"),
				(self.company, "2027-01"),
				(second, "2026-12"),
				(self.company, "2026-12"),
				(second, "2027-01"),
				(second, "2026-07"),
			],
		)
		self.assertTrue(all(entry.args[1] == "calendar" for entry in compute.call_args_list))
		self.assertEqual({entry.args[3] for entry in compute.call_args_list}, {"posting", "due"})

	def test_dispatch_chain_bounded(self):
		turns = [(self.company, "2026-11", "due"), (self.company, "2026-11", "posting")]
		with (
			patch.object(warm, "_work", return_value=turns),
			patch.object(warm, "monotonic", side_effect=[0, 1, constants.WARM_SLICE_S]),
			patch.object(warm, "_warm_basis") as compute,
			patch.object(leases, "hold", wraps=leases.hold) as hold,
		):
			warm.dispatch()
		compute.assert_called_once_with(*turns[0])
		[queued] = self.enqueue.call_args_list
		self.assertEqual(queued.args, (jobs.WARM_METHOD,))
		self.assertEqual(queued.kwargs["queue"], "default")
		self.assertLessEqual(queued.kwargs["timeout"], constants.WARM_SLICE_S)
		self.assertNotIn("job_id", queued.kwargs)
		self.assertEqual(queued.kwargs["work"], turns[1:])
		token = queued.kwargs["lease_token"]
		self.assertEqual(frappe.cache.get(keys.warm_lease_key()), token.encode())
		hold.assert_called_with(keys.warm_lease_key(), token, constants.LEASE_TTL_S)

	def test_warm_skips_month_with_held_lease(self):
		ym = "2026-12"
		key = keys.compute_lease_key(self.company, "calendar", ym, "due")
		frappe.cache.set(key, "other")
		with (
			patch.object(warm, "_work", return_value=[(self.company, ym, "due")]),
			patch.object(calendar, "compute_month") as compute,
		):
			warm.dispatch()
		compute.assert_not_called()
		self.assertEqual(frappe.cache.get(key), b"other")

	def test_second_warm_chain_ends_on_lease(self):
		frappe.cache.set(keys.warm_lease_key(), "other")
		with patch.object(warm, "_work") as build_work, patch.object(warm, "_warm_basis") as compute:
			warm.dispatch()
			warm.dispatch(lease_token="older", work=[(self.company, "2026-12", "due")])
		build_work.assert_not_called()
		compute.assert_not_called()
		self.enqueue.assert_not_called()
		self.assertEqual(frappe.cache.get(keys.warm_lease_key()), b"other")

	def test_warm_lease_expired_in_queue_reclaimed(self):
		def check_token(*_args):
			self.assertEqual(frappe.cache.get(keys.warm_lease_key()), b"same-owner")

		with patch.object(warm, "_warm_basis", side_effect=check_token) as compute:
			warm.dispatch(lease_token="same-owner", work=[(self.company, "2026-12", "due")])
		compute.assert_called_once_with(self.company, "2026-12", "due")
		self.assertIsNone(frappe.cache.get(keys.warm_lease_key()))

	def test_request_writes_index_state_only_by_create(self):
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			self.open_page(None)
			self.open_page(self.current())
		writes = [
			entry.args[0]
			for entry in sql.call_args_list
			if entry.args[0].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE"))
		]
		self.assertEqual(len(writes), 1)
		self.assertTrue(writes[0].startswith(f"INSERT IGNORE INTO `{state.TABLE}`"))

	def test_delta_enqueues_warm_only_when_enabled(self):
		run = SimpleNamespace(
			company=self.company, lock=Mock(spec=["assert_held"]), target=None, deferred=set()
		)
		for enabled, months in ((False, {_NOW.date()}), (True, set()), (True, {_NOW.date()})):
			with self.subTest(enabled=enabled, bumped=bool(months)):
				slice_ = delta._Slice(run)
				slice_.months = months
				slice_.ple = slice_.invoice = {"done": True}
				slice_.row = SimpleNamespace(invoice_wm=_NOW, cache_token="token", building_version=0)
				slice_.pos = Mock()
				callbacks = CallbackManager()
				with (
					switches.triggers_on_in_test(enabled),
					patch.object(slice_, "_marks", return_value={}),
					patch.object(slice_, "_seen", return_value=None),
					patch.object(delta.book_month, "bump"),
					patch.object(jobs, "enqueue_warm") as enqueue,
					patch.object(frappe.db, "after_commit", callbacks),
					patch.object(frappe.db, "commit") as commit,
				):
					slice_._finish()
					commit.assert_called_once()
					enqueue.assert_not_called()
					callbacks.run()
					self.assertEqual(enqueue.call_count, int(enabled and bool(months)))


def _clear_company_cache(company):
	for key in frappe.cache.scan_iter(match=f"{keys.company_prefix(company)}:*"):
		frappe.cache.delete(key)


def _fork_open(site, sites_path, company, barrier, writer):
	# Keep the inherited socket alive until the fork exits.
	_INHERITED_CONNECTIONS.append(frappe.local.db)
	frappe.init(site, sites_path=sites_path, force=True)
	frappe.connect()
	enqueue = Mock()
	try:
		frappe.db.sql("SET SESSION innodb_lock_wait_timeout = %s", (1,))
		current = state.get(company)
		barrier.wait(timeout=10)
		with switches.triggers_on_in_test(), patch.object(jobs, "enqueue_first_fill", enqueue):
			triggers.page_open(SimpleNamespace(company=company), SimpleNamespace(state=current))
			frappe.db.commit()
		writer.send(enqueue.call_count)
	finally:
		writer.close()
		frappe.destroy()


def _join_child(child):
	if child.is_alive():
		child.terminate()
	child.join(5)
