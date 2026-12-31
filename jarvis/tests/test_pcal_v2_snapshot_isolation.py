"""#3324: the open-item index on a MariaDB with `innodb_snapshot_isolation` ON (the default from 11.6.2).

A job reads the Index State row, then the lock grant commits to it on a connection of its own, so the
`FOR UPDATE` of `begin_write` meets a snapshot that is too old (error 1020). `armed()` makes a server with the
setting OFF behave the same. The rows are committed: they carry the `_JPC2_` prefix and the classes delete them.

`FenceReplayCase` pins the replay, the `Armed*PathCase` classes prove each blocked path, `ArmedPageOpenCase`
opens the calendar in a real request and `ArmedBuildCase` runs whole builds.

Run: bench --site test_jarvis run-tests --module jarvis.tests.test_pcal_v2_snapshot_isolation
"""

import contextlib
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.utils import add_days, now_datetime

from jarvis.chat import txn
from jarvis.payment_calendar import api_v2
from jarvis.payment_calendar.open_index import bench_slots, rebuild, rebuild_flip, reconcile, state, writer
from jarvis.payment_calendar.open_index.constants import REBUILD_SLICE_S
from jarvis.payment_calendar.open_index.lock import writer_lock
from jarvis.payment_calendar.v2 import overview, schedule, states, switches, triggers
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.tests.race_harness import (
	assert_fix_closes_race,
	other_connection,
	snapshot_isolation_off,
	snapshot_isolation_on,
)
from jarvis.tests.test_pcal_v2_index_oracle import _signature
from jarvis.tests.test_pcal_v2_rebuild import (
	RebuildBase,
	_sql_set,
	_state_row,
	_summary,
	_wipe,
)
from jarvis.tests.test_pcal_v2_rebuild_flip import NEW_BUILD, OLD_BUILD, FlipBase, JanitorBase
from jarvis.tests.test_pcal_v2_state import PREFIX, STATE_TABLE, _company, _seeded

OPENED = datetime(2026, 12, 5, 12, 0, 0)


@contextlib.contextmanager
def armed():
	"""Snapshot isolation ON for this connection and each new one (the lock's); yields the list of new ones."""
	isolation = frappe.db.sql(
		"SHOW SESSION VARIABLES WHERE Variable_name IN ('tx_isolation', 'transaction_isolation')"
	)
	if {value for _, value in isolation} != {"REPEATABLE-READ"}:
		raise AssertionError(f"the race needs REPEATABLE-READ, the session has {isolation!r}")
	connections = []
	real = frappe.db.get_connection

	def connect():
		connection = real()
		with connection.cursor() as cursor:
			cursor.execute("SET SESSION innodb_snapshot_isolation=ON")
			cursor.execute("SELECT @@session.innodb_snapshot_isolation")
			if int(cursor.fetchone()[0]) != 1:
				raise AssertionError("innodb_snapshot_isolation did not turn on for a new connection")
		connections.append(connection)
		return connection

	with snapshot_isolation_on(), patch.object(frappe.db, "get_connection", connect):
		yield connections


def _hold_write(company: str) -> None:
	"""An uncommitted write of the caller."""
	frappe.db.sql(f"UPDATE `{STATE_TABLE}` SET error_code = 'held' WHERE name = %s", (company,))


def _commit_elsewhere(query: str, values: tuple) -> None:
	with other_connection() as db:
		db.sql(query, values)
		db.commit()


def _insert_elsewhere(company: str) -> None:
	_commit_elsewhere(f"INSERT INTO `{STATE_TABLE}` (name, company) VALUES (%s, %s)", (company, company))


def _assert_path_closes(testcase, setup, action, check) -> None:
	"""One blocked path: `action`, armed, on what `setup` committed. `check` must fail without the replay."""

	def scenario():
		_wipe(testcase.company)
		with snapshot_isolation_off():  # or the setup itself stops at the bug
			prepared = setup()
		with armed(), patch.object(writer, "_BACKOFF_S", 0):
			try:
				return action(prepared)
			finally:
				frappe.db.rollback()

	assert_fix_closes_race(testcase, scenario, check)


class FenceReplayCase(TestCase):
	@classmethod
	def tearDownClass(cls):
		frappe.db.rollback()
		frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name LIKE %s", (f"{PREFIX}%",))
		frappe.db.commit()

	def setUp(self):
		# The companies of these tests are made up.
		patcher = patch.object(state, "company_exists", return_value=True)
		patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.db.rollback()

	# --- begin_write --------------------------------------------------------------------------------

	def read_lock_begin(self):
		"""The order of a job: read the row, take the writer lock (its grant commits to the row), fence."""
		company = _seeded()
		with armed() as connections:
			try:
				state.get(company)
				with writer_lock(company) as lock:
					return state.begin_write(lock), lock.epoch, connections
			finally:
				frappe.db.rollback()

	def test_read_then_lock_then_begin_write(self):
		row, epoch, connections = assert_fix_closes_race(self, self.read_lock_begin)
		self.assertEqual(row.writer_epoch, epoch)
		self.assertTrue(connections)

	def test_replay_logs_one_labelled_warning(self):
		replays = {"pcal2_begin_write": self.read_lock_begin, "pcal2_state_create": self.read_commit_create}
		for label, replay in replays.items():
			with self.subTest(label=label), patch.object(frappe, "logger") as logger:
				replay()
				warning = logger.return_value.warning
				warning.assert_called_once()
				self.assertIn(label, warning.call_args.args)

	def assert_not_replayed(self, hold_work):
		"""Work of the caller is pending at the fence: the error goes to the owner of the transaction."""
		company, other = _seeded(), _seeded()
		with armed():
			state.get(company)
			hold_work(other)
			with (
				writer_lock(company) as lock,
				patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback,
				self.assertRaises(frappe.QueryDeadlockError),
			):
				state.begin_write(lock)
		rollback.assert_not_called()

	def test_pending_write_is_not_replayed(self):
		self.assert_not_replayed(_hold_write)

	def test_pending_callback_is_not_replayed(self):
		self.assert_not_replayed(lambda _other: frappe.db.after_commit.add(lambda: None))

	def test_no_conflict_is_one_query(self):
		company, other = _seeded(), _seeded()
		with snapshot_isolation_off():
			_hold_write(other)
			with (
				writer_lock(company) as lock,
				patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql,
				patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback,
				patch.object(frappe.db, "commit", wraps=frappe.db.commit) as commit,
			):
				state.begin_write(lock)
			self.assertEqual(sql.call_count, 1)
			rollback.assert_not_called()
			commit.assert_not_called()
			self.assertEqual(state.get(other).error_code, "held")

	def test_second_begin_write_in_a_slice_keeps_writes(self):
		company = _seeded()
		with armed(), patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback:
			state.get(company)
			with writer_lock(company) as lock:
				state.save(lock, state.begin_write(lock), {"error_code": "x"})
				second = state.begin_write(lock)
		self.assertEqual(second.error_code, "x")
		rollback.assert_called_once()

	# --- create -------------------------------------------------------------------------------------

	def test_create_after_another_insert(self):
		def scenario():
			company = _company()
			with armed():
				try:
					self.assertIsNone(state.get(company))
					_insert_elsewhere(company)
					created = state.create(company)
					rows = frappe.db.sql(f"SELECT name FROM `{STATE_TABLE}` WHERE name = %s", (company,))
					return created, len(rows)
				finally:
					frappe.db.rollback()

		self.assertEqual(assert_fix_closes_race(self, scenario), (False, 1))

	def test_create_with_pending_write_is_not_replayed(self):
		company, other = _company(), _seeded()
		with armed():
			state.get(company)
			_hold_write(other)
			_insert_elsewhere(company)
			with (
				patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback,
				self.assertRaises(frappe.QueryDeadlockError),
			):
				state.create(company)
		rollback.assert_not_called()

	def read_commit_create(self):
		"""Read the row, let another connection commit to it, then create."""
		company = _seeded()
		with armed():
			try:
				state.get(company)
				_commit_elsewhere(
					f"UPDATE `{STATE_TABLE}` SET last_opened = %s WHERE name = %s", (OPENED, company)
				)
				return state.create(company), state.get(company).last_opened
			finally:
				frappe.db.rollback()

	def test_page_open_with_a_pending_write_is_not_retried(self):
		company, other = _company(), _seeded()
		with armed(), switches.triggers_on_in_test():
			state.get(company)
			_hold_write(other)
			_insert_elsewhere(company)
			with (
				patch.object(frappe.db, "rollback", wraps=frappe.db.rollback) as rollback,
				self.assertRaises(frappe.QueryDeadlockError),
			):
				triggers.page_open(SimpleNamespace(company=company), SimpleNamespace(state=None))
		rollback.assert_not_called()

	def test_create_after_a_commit_to_the_row(self):
		self.assertEqual(assert_fix_closes_race(self, self.read_commit_create), (False, OPENED))

	def test_create_after_the_company_is_deleted(self):
		def scenario():
			company = _seeded()
			# the company is there on the old snapshot and gone at the replay
			with armed(), patch.object(state, "company_exists", side_effect=[True, False]):
				try:
					state.get(company)
					_commit_elsewhere(f"DELETE FROM `{STATE_TABLE}` WHERE name = %s", (company,))
					return state.create(company), state.get(company)
				finally:
					frappe.db.rollback()

		self.assertEqual(assert_fix_closes_race(self, scenario), (False, None))


class ArmedRebuildPathCase(RebuildBase):
	"""The entry points of a rebuild that read the state row and then fence on it."""

	prefix_tag = "snpr"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)

	def test_start_rebuild(self):
		def setup():
			state.create(self.company)
			frappe.db.commit()

		_assert_path_closes(
			self, setup, lambda _: rebuild.start_rebuild(self.company, "first_fill"), self.assertTrue
		)

	def test_resume_if_dead(self):
		def setup():
			self.started()
			old = now_datetime() - timedelta(seconds=2 * REBUILD_SLICE_S + 60)
			_sql_set(self.company, building_heartbeat=old)

		_assert_path_closes(self, setup, lambda _: rebuild.resume_if_dead(self.company), self.assertTrue)

	def test_retry_failed(self):
		def setup():
			row = self.started()
			failed_at = now_datetime() - timedelta(hours=7)
			checkpoint = {
				**row.rebuild_checkpoint,
				"resumes": rebuild.RESUME_CAP,
				"resume_failed_at": failed_at.isoformat(),
			}
			_sql_set(
				self.company,
				last_rebuild_outcome="failed",
				error_code="ResumeCap",
				building_heartbeat=failed_at - timedelta(minutes=10),
				rebuild_checkpoint=json.dumps(checkpoint),
			)

		_assert_path_closes(
			self,
			setup,
			lambda _: rebuild.retry_failed(self.company, _state_row(self.company)),
			self.assertTrue,
		)

	def test_resume_parked(self):
		self.enterContext(
			patch.object(bench_slots, "_SLOT_PREFIX", f"jarvis:pcal2:test:bench_build:{uuid4().hex}:")
		)
		self.enterContext(patch.object(bench_slots.constants, "BENCH_BUILD_SLOTS", 1))

		def setup():
			checkpoint = {**self.started().rebuild_checkpoint, "parked_at": now_datetime().isoformat()}
			_sql_set(self.company, building_large=0, rebuild_checkpoint=json.dumps(checkpoint))

		_assert_path_closes(
			self,
			setup,
			lambda _: rebuild.resume_parked(self.company, _state_row(self.company)),
			self.assertTrue,
		)


class ArmedReplayPathCase(FlipBase):
	"""The replay slice and the window recompute, on a build that waits for its replay."""

	prefix_tag = "snpf"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)
		cls.fx.invoice(side="Payable", terms=0)

	def test_replay_slice(self):
		_assert_path_closes(
			self,
			lambda: self.to_replay().building_version,
			lambda version: rebuild.run_rebuild_slice(self.company, version),
			lambda outcome: self.assertIn(outcome, (rebuild.CONTINUE, rebuild.FLIPPED)),
		)

	def test_window_recompute(self):
		def setup():
			row = self.to_replay()
			self.sql_json(rebuild_checkpoint={**row.rebuild_checkpoint, "window_recompute": ["Payable"]})
			return row.building_version

		def recompute(version):
			with patch.object(
				rebuild_flip._SideWindow,
				"_write_outliers",
				autospec=True,
				side_effect=rebuild_flip._SideWindow._write_outliers,
			) as write_outliers:
				rebuild_flip._Replay(self.company, version)._recompute_windows()
			return _state_row(self.company).rebuild_checkpoint["window_recompute"], write_outliers.called

		_assert_path_closes(self, setup, recompute, lambda result: self.assertEqual(result, ([], True)))


class ArmedJanitorPathCase(JanitorBase):
	prefix_tag = "snpj"

	def test_janitor(self):
		def setup():
			self.state_with(self.company, build_version=NEW_BUILD)
			self.seed(self.company, OLD_BUILD)
			self.seed(self.company, NEW_BUILD)

		def sweep(_):
			rebuild.janitor_company(self.company)
			return self.rows(self.company, OLD_BUILD), self.rows(self.company, NEW_BUILD)

		# 3 rows in each of the 3 seeded tables
		_assert_path_closes(self, setup, sweep, lambda rows: self.assertEqual(rows, (0, 9)))


class ArmedPageOpenCase(RebuildBase):
	"""Two users open the calendar of a new company. The permission check of a request leaves cache callbacks
	pending, so the replay of `state.create` refuses and `page_open` has to retry."""

	prefix_tag = "snpo"

	def open_overview(self, isolation):
		"""`get_overview(refresh=1)` while another user commits the state row after this request's snapshot."""
		_wipe(self.company)
		at_create, created = [], []
		real_create = state.create

		def create(company):
			if not at_create:
				at_create.append((frappe.db.transaction_writes, txn.replay_is_safe()))
				_insert_elsewhere(company)
			created.append(real_create(company))
			return created[-1]

		with (
			isolation(),
			switches.triggers_on_in_test(),
			patch.object(state, "create", create),
			patch.object(triggers.jobs, "enqueue_first_fill") as first_fill,
			patch.object(frappe, "logger") as logger,
		):
			response = api_v2.get_overview(self.company, refresh=1)
			frappe.db.rollback()  # a new snapshot: with the setting OFF the request's one is still open
			rows = frappe.db.sql(f"SELECT name FROM `{STATE_TABLE}` WHERE name = %s", (self.company,))
		return frappe._dict(
			response=response,
			at_create=at_create,
			created=created,
			rows=len(rows),
			first_fills=first_fill.call_count,
			warnings=[call.args for call in logger.return_value.warning.call_args_list],
		)

	def assert_left_to_the_other_user(self, opened) -> None:
		"""The other user's row stays the only one, and this request queued no first fill."""
		self.assertEqual((opened.created, opened.rows, opened.first_fills), ([False], 1, 0))

	def test_overview_when_another_user_made_the_row(self):
		def check(opened):
			self.assertTrue(opened.response["ok"], opened.response)
			self.assertEqual(opened.response["data"]["state"], "preparing")
			self.assert_left_to_the_other_user(opened)
			# no write of its own: the pending callbacks alone make a replay unsafe
			self.assertEqual(opened.at_create, [(0, False)])
			self.assertEqual(sum("pcal2_page_open_create" in args for args in opened.warnings), 1)

		assert_fix_closes_race(self, lambda: self.open_overview(armed), check)
		with self.subTest("the read failed: the page still opens, the error of the read stays"):
			with patch.object(overview, "_read_overview", side_effect=TemporarilyUnavailable):
				opened = self.open_overview(armed)
			self.assertEqual(opened.response["code"], "temporarily_unavailable")
			self.assert_left_to_the_other_user(opened)
		with self.subTest("setting OFF"):
			opened = self.open_overview(snapshot_isolation_off)
			self.assertEqual(opened.response["data"]["state"], "preparing")
			self.assert_left_to_the_other_user(opened)


class ArmedBuildCase(FlipBase):
	"""A whole build with the setting ON, in the selector mode that customers run (`on`)."""

	prefix_tag = "snpe"
	selector_default = None

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		invoice = fx.invoice(amount=100, terms=2)
		fx.payment_entry(invoice, amount=25, term=f"{fx.prefix}-Term-1")
		fx.invoice(terms=0, due_date=add_days(fx.today, 600))  # an outlier term
		fx.invoice(side="Payable", terms=2)

	def assert_selector_on(self) -> None:
		self.assertEqual(_state_row(self.company).rebuild_checkpoint["select"]["mode"], "on")

	def assert_built_by_the_selector(self, row) -> None:
		"""The flip clears the checkpoint and a build can fall back to the full pass: the summary tells."""
		self.assertGreater(row.build_version, 0)
		self.assertEqual(row.building_version, 0)
		self.assertIsNone(row.error_code)
		summary = _summary(self.company, row.build_version)
		self.assertEqual(summary["mode_effective"], "on")
		self.assertEqual(summary["counters"]["open_fallback"], "")

	def test_first_fill_to_ready(self):
		with snapshot_isolation_off():
			self.started()
			expected = _signature(self.company, self.run_to_flip().build_version)
		self.assertTrue(all(expected.values()), expected)  # items, outliers and Open Day rows
		_wipe(self.company)
		with armed():
			state.create(self.company)
			frappe.db.commit()
			triggers.first_fill(self.company)
			self.assert_selector_on()
			# before the reconcile: it repairs a wrong build, and adds its own summary row
			row = self.run_to_flip()
			self.assert_built_by_the_selector(row)
			self.assertEqual(_signature(self.company, row.build_version), expected)
			reconcile.run_reconcile(self.company, full=True)
			row = _state_row(self.company)
		self.assertIsNone(row.error_code)
		self.assertEqual(states.overview_state(row, now_datetime(), updating=set()).state, "ready")
		self.assertEqual(_signature(self.company, row.build_version), expected)

	def test_tick_starts_a_never_started_company(self):
		state.create(self.company)
		_sql_set(self.company, last_opened=now_datetime())
		with armed():
			schedule._Tick()._visit(self.company, None)
		self.assertGreater(_state_row(self.company).building_version, 0)

	def test_tick_recovers_a_failed_replay(self):
		with snapshot_isolation_off():
			version = self.to_replay().building_version
		_sql_set(
			self.company,
			error_code="WriteConflict@replay",
			last_rebuild_outcome="failed",
			building_heartbeat=now_datetime() - timedelta(hours=1),
		)
		self.enqueue.reset_mock()
		with armed():
			schedule._Tick()._visit(self.company, None)
			self.assertEqual(
				[call.kwargs["build_version"] for call in self.enqueued("rebuild_slice")], [version]
			)
			self.assert_selector_on()
			row = self.run_to_flip()
		self.assert_built_by_the_selector(row)
		self.assertEqual(row.build_version, version)
