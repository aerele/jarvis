"""#3324: the open-item index on a MariaDB with `innodb_snapshot_isolation` ON (the default from 11.6.2).

A job reads the Index State row, then the lock grant commits to it on a connection of its own, so the
`FOR UPDATE` of `begin_write` meets a snapshot that is too old (error 1020). `armed()` makes a server with the
setting OFF behave the same. The rows are committed: they carry the `_JPC2_` prefix and the classes delete them.

`FenceReplayCase` pins the replay, the `Armed*PathCase` classes prove each blocked path, `ArmedPageOpenCase`
opens the calendar in a real request and `ArmedBuildCase` runs whole builds.

A Company delete and a preferences save cannot use that replay as they are. `AllowStaleViewLocksCase`,
`ArmedCompanyDeleteCase` and `ArmedPurgeCase` pin the purge's session switch and its blank-out of a sample that
a flip commits during the delete; `ArmedPreferencesCase` pins the fresh view of the save.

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

from jarvis.chat import txn, usage
from jarvis.payment_calendar import api_v2, lifecycle, preferences
from jarvis.payment_calendar.open_index import (
	bench_slots,
	build_summary,
	purge,
	rebuild,
	rebuild_flip,
	reconcile,
	state,
	writer,
)
from jarvis.payment_calendar.open_index.constants import REBUILD_SLICE_S, SELECTOR_VERSION
from jarvis.payment_calendar.open_index.lock import writer_lock
from jarvis.payment_calendar.v2 import constants, overview, prefs, schedule, states, switches, triggers
from jarvis.payment_calendar.v2.errors import TemporarilyUnavailable
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.race_harness import (
	assert_fix_closes_race,
	open_read_view,
	other_connection,
	snapshot_isolation_off,
	snapshot_isolation_on,
)
from jarvis.tests.test_pcal_v2_index_oracle import _signature
from jarvis.tests.test_pcal_v2_lifecycle import (
	BUILDING,
	MONTH_TABLE,
	NEW,
	SUMMARY_TABLE,
	LifecycleBase,
	_count,
)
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
SAMPLE = '["Sales Invoice|SINV-1"]'
RESTORE = "SET SESSION innodb_snapshot_isolation=ON"
SETTINGS_TABLE = f"tab{preferences.DOCTYPE}"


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


def _isolation() -> int:
	return int(frappe.db.sql("SELECT @@session.innodb_snapshot_isolation")[0][0])


@contextlib.contextmanager
def _recorded_sql(refuse: str | None = None):
	"""The statements of the block. One that holds `refuse` fails as on a lost connection."""
	real = frappe.db.sql
	seen = []

	def record(query, *args, **kwargs):
		seen.append(str(query))
		if refuse and refuse in str(query):
			raise frappe.db.OperationalError(2013, "Lost connection")
		return real(query, *args, **kwargs)

	with patch.object(frappe.db, "sql", record):
		yield seen


def _set_statements(seen: list[str]) -> list[str]:
	return [query for query in seen if query.startswith("SET ")]


class AllowStaleViewLocksCase(TestCase):
	def tearDown(self):
		frappe.db.rollback()

	def test_off_in_the_body_and_on_after_it(self):
		with snapshot_isolation_on():
			with txn.allow_stale_view_locks():
				self.assertEqual(_isolation(), 0)
			self.assertEqual(_isolation(), 1)

	def test_on_again_after_an_error(self):
		with snapshot_isolation_on():
			with self.assertRaises(ValueError), txn.allow_stale_view_locks():
				raise ValueError
			self.assertEqual(_isolation(), 1)

	def test_the_inner_call_of_a_nested_use_does_nothing(self):
		with snapshot_isolation_on(), txn.allow_stale_view_locks():
			with _recorded_sql() as seen, txn.allow_stale_view_locks():
				pass
			self.assertEqual(_set_statements(seen), [])
			self.assertEqual(_isolation(), 0)

	def test_setting_off_runs_no_set(self):
		with snapshot_isolation_off(), _recorded_sql() as seen, txn.allow_stale_view_locks():
			pass
		self.assertEqual(_set_statements(seen), [])

	def test_server_without_the_variable_runs_no_set(self):
		with patch.object(frappe.db, "sql", return_value=()) as sql, txn.allow_stale_view_locks():
			pass
		sql.assert_called_once()  # the SHOW

	def test_other_database_runs_no_statement(self):
		with (
			patch.object(frappe.db, "db_type", "postgres"),
			patch.object(frappe.db, "sql") as sql,
			txn.allow_stale_view_locks(),
		):
			pass
		sql.assert_not_called()

	def test_a_failed_restore_is_reported(self):
		with snapshot_isolation_on(), _recorded_sql(refuse=RESTORE):
			with self.assertRaises(frappe.db.OperationalError), txn.allow_stale_view_locks():
				pass

	def test_a_failed_restore_does_not_hide_the_first_error(self):
		with snapshot_isolation_on(), _recorded_sql(refuse=RESTORE):
			with self.assertRaises(ValueError), txn.allow_stale_view_locks():
				raise ValueError


def _make_company() -> str:
	"""A real Company with the cost centers that ERPNext's `on_trash` removes, committed."""
	name = f"{PREFIX}del{uuid4().hex[:8]}"
	company = frappe.new_doc(
		"Company",
		company_name=name,
		abbr=name,
		default_currency="INR",
		country="United States",
		enable_perpetual_inventory=0,
	)
	with (
		patch.dict(frappe.flags, {"ignore_chart_of_accounts": True}),
		patch.object(company, "create_default_departments"),
	):
		company.insert()
	frappe.db.commit()
	return company.name


def _drop_company(company: str) -> None:
	frappe.db.rollback()
	if frappe.db.exists("Company", company):
		frappe.delete_doc("Company", company)
	frappe.db.delete("Deleted Document", {"deleted_doctype": "Company", "deleted_name": company})
	frappe.db.delete("ToDo", {"description": company})
	frappe.db.commit()  # `_wipe` starts with a rollback
	_wipe(company)


class ArmedCompanyDeleteCase(TestCase):
	"""A real Company delete after a calendar job committed to the Index State row that the delete removes."""

	def setUp(self):
		require_calendar_test_site()
		frappe.db.rollback()
		patcher = patch.object(frappe, "enqueue")
		patcher.start()
		self.addCleanup(patcher.stop)

	def delete_after_a_job_commit(self):
		company = _make_company()
		self.addCleanup(_drop_company, company)
		state.create(company)
		frappe.db.commit()
		self.assertTrue(frappe.db.count("Cost Center", {"company": company}))
		with armed():
			try:
				state.get(company)  # the delete has its view before the job commits
				earlier = frappe.get_doc({"doctype": "ToDo", "description": company}).insert()
				_commit_elsewhere(
					f"UPDATE `{STATE_TABLE}` SET last_opened = %s WHERE name = %s", (OPENED, company)
				)
				frappe.delete_doc("Company", company)
				frappe.db.commit()
				return (
					frappe.db.exists("Company", company),
					frappe.db.count("Cost Center", {"company": company}),
					state.get(company),
					bool(frappe.db.exists("ToDo", earlier.name)),
					_isolation(),
				)
			finally:
				frappe.db.rollback()

	def test_company_delete_after_a_job_commit(self):
		outcome = assert_fix_closes_race(self, self.delete_after_a_job_commit)
		self.assertEqual(outcome, (None, 0, None, True, 1))


def _samples(company: str) -> list:
	frappe.db.rollback()
	rows = frappe.db.sql(f"SELECT sample FROM `{SUMMARY_TABLE}` WHERE company = %s", (company,))
	return [row[0] for row in rows]


def _state_rows(company: str) -> int:
	frappe.db.rollback()
	return frappe.db.sql(f"SELECT COUNT(*) FROM `{STATE_TABLE}` WHERE name = %s", (company,))[0][0]


INSERT_SUMMARY = (
	f"INSERT INTO `{SUMMARY_TABLE}` (name, company, build_version, selector_version, sample, creation, modified) "
	"VALUES (%s, %s, %s, %s, %s, NOW(6), NOW(6))"
)


def _summary_values(company: str, version: int, sample: str | None) -> tuple:
	return (build_summary.summary_name(company, version), company, version, SELECTOR_VERSION, sample)


def _insert_summary_elsewhere(company: str, *, sample: str | None = SAMPLE) -> None:
	_commit_elsewhere(INSERT_SUMMARY, _summary_values(company, NEW, sample))


def _flip_elsewhere(company: str) -> None:
	"""What a flip commits in one transaction: the new build of the state row and the summary row of that build."""
	with other_connection() as db:
		db.sql(f"UPDATE `{STATE_TABLE}` SET build_version = %s WHERE name = %s", (BUILDING, company))
		db.sql(INSERT_SUMMARY, _summary_values(company, BUILDING, SAMPLE))
		db.commit()


def _trash(company: str) -> None:
	lifecycle.on_company_trash(frappe._dict(name=company))


class ArmedPurgeCase(LifecycleBase):
	def blank_without_a_state_row(self):
		company = self.company()
		self.seed_summary(company, NEW, sample=SAMPLE)
		with armed():
			try:
				open_read_view()
				_commit_elsewhere(
					f"UPDATE `{SUMMARY_TABLE}` SET verdict = 'miss' WHERE company = %s", (company,)
				)
				purge.purge_in_transaction(company, blank_sample=True)
				self.commit()
				return _samples(company)
			finally:
				frappe.db.rollback()

	def test_sample_blank_out_without_a_state_row(self):
		self.assertEqual(assert_fix_closes_race(self, self.blank_without_a_state_row), [None])

	def test_setting_is_on_after_a_purge_and_after_a_failed_one(self):
		company = self.company()
		self.full(company)
		with snapshot_isolation_on():
			with (
				patch.object(purge, "_versions", side_effect=RuntimeError),
				self.assertRaises(RuntimeError),
			):
				purge.purge_in_transaction(company)
			self.assertEqual(_isolation(), 1)
			self.assertEqual(purge.purge_in_transaction(company), [NEW])
			self.assertEqual(_isolation(), 1)

	def test_purge_without_work_runs_no_switch_statement(self):
		company = self.company()
		with snapshot_isolation_on(), _recorded_sql() as seen:
			self.assertIsNone(purge.purge_in_transaction(company, blank_sample=True))
		self.assertEqual([query for query in seen if "innodb_snapshot_isolation" in query], [])

	def after_a_flip(self, delete, end) -> tuple[int, list]:
		"""State rows and samples after `delete` and `end`, when a flip committed after the view of the delete."""
		company = self.company()
		self.full(company)
		with armed():
			try:
				state.get(company)  # the delete has its view before the flip commits
				_flip_elsewhere(company)
				delete(company)
				end()
				return _state_rows(company), _samples(company)
			finally:
				frappe.db.rollback()

	def test_sample_of_a_flip_during_the_delete_goes_with_the_commit(self):
		with patch.object(purge, "_after_commit"):  # no step after the commit, and no job
			outcome = assert_fix_closes_race(self, lambda: self.after_a_flip(_trash, self.commit))
		self.assertEqual(outcome, (0, [None]))

	def test_rollback_of_the_delete_keeps_the_sample_of_a_flip(self):
		self.assertEqual(self.after_a_flip(_trash, frappe.db.rollback), (1, [SAMPLE]))

	def test_purge_that_keeps_samples_keeps_the_sample_of_a_flip(self):
		# the retention drop and the survivor of a merge
		self.assertEqual(self.after_a_flip(purge.purge_in_transaction, self.commit), (0, [SAMPLE]))

	def test_name_of_the_current_build_goes_in_only_when_the_view_has_no_row(self):
		for label, build_version, has_row, updates in (
			("no row of the build", NEW, False, 1),
			("a row of the build", NEW, True, 0),
			("no build", 0, False, 0),
		):
			with self.subTest(label):
				company = self.company()
				self.seed_state(company, build_version=build_version)
				if has_row:
					_insert_summary_elsewhere(company, sample=None)
				with snapshot_isolation_on(), _recorded_sql() as seen:
					purge.purge_in_transaction(company, blank_sample=True)
				written = [q for q in seen if q.startswith("UPDATE") and SUMMARY_TABLE in q]
				self.assertEqual(len(written), updates)

	def purge_after_a_change_of_the_month_rows(self) -> tuple[int, int]:
		company = self.company()
		self.full(company)
		with armed():
			try:
				state.get(company)  # the delete has its view before the change commits
				_commit_elsewhere(
					f"UPDATE `{MONTH_TABLE}` SET generation = generation + 1 WHERE company = %s", (company,)
				)
				purge.purge_in_transaction(company)
				self.commit()
				return _state_rows(company), _count(MONTH_TABLE, company)
			finally:
				frappe.db.rollback()

	def test_purge_after_a_change_of_the_month_rows(self):
		self.assertEqual(assert_fix_closes_race(self, self.purge_after_a_change_of_the_month_rows), (0, 0))

	def test_state_row_made_during_the_delete_is_left_to_the_tick(self):
		"""No state row in the view: the delete blanks only what it sees. A flip needs a state row, so a new sample
		comes with one, which the delete leaves; the tick purges the row of a company that is gone, with the
		blank-out."""
		company = self.company()
		with armed():
			open_read_view()
			_commit_elsewhere(
				f"INSERT INTO `{STATE_TABLE}` (name, company, last_opened) VALUES (%s, %s, NOW(6))",
				(company, company),
			)
			_insert_summary_elsewhere(company)
			lifecycle.on_company_trash(frappe._dict(name=company))
			self.commit()
		self.assertEqual((_state_rows(company), _samples(company)), (1, [SAMPLE]))
		now = now_datetime()
		visited = rebuild.active_or_building_rows(now - schedule.ACTIVE_FOR, now - constants.DELTA_ACTIVE)
		self.assertIn(company, [name for name, _parked in visited])
		with patch.object(state, "company_exists", return_value=False):
			schedule._Tick()._visit(company, None)
		self.assertEqual((_state_rows(company), _samples(company)), (0, [None]))


def _selection(accounts: list[str]) -> str:
	return json.dumps({"company": ArmedPreferencesCase.values["company"], "accounts": accounts})


def _stored_selection(user: str) -> dict | None:
	stored = frappe.db.get_value(preferences.DOCTYPE, {"user": user}, preferences.FIELD)
	return json.loads(stored) if stored else None


def _drop_user(user: str) -> None:
	frappe.db.rollback()
	frappe.set_user("Administrator")
	frappe.db.delete(preferences.DOCTYPE, {"user": user})
	frappe.delete_doc("User", user, ignore_permissions=True, force=True, delete_permanently=True)
	# What the insert and the delete of a User leave: its Contact, the permission log, the settings it removed.
	for contact in frappe.get_all("Contact Email", {"email_id": user}, pluck="parent"):
		frappe.delete_doc("Contact", contact, ignore_permissions=True, force=True, delete_permanently=True)
	frappe.db.delete("Permission Log", {"for_doctype": "User", "for_document": user})
	frappe.db.delete("Deleted Document", {"deleted_name": user})
	frappe.db.commit()


class ArmedPreferencesCase(TestCase):
	"""`set_preferences` with the real access check, which leaves cache callbacks pending."""

	values = {"company": f"{PREFIX}company", "view": "posting", "amount_basis": "net", "currency": "party"}

	def setUp(self):
		frappe.db.rollback()
		self.addCleanup(frappe.set_user, frappe.session.user)
		patcher = patch.object(prefs.permissions, "require_company")
		self.require_company = patcher.start()
		self.addCleanup(patcher.stop)

	def make_user(self, accounts: list[str] | None = None) -> str:
		"""A committed Jarvis user as the session user; without `accounts` it has no settings row."""
		frappe.set_user("Administrator")
		user = (
			frappe.get_doc(
				doctype="User",
				email=f"{PREFIX}{uuid4().hex}@example.com",
				first_name="Snapshot",
				send_welcome_email=0,
				user_type="System User",
				roles=[{"role": "Jarvis User"}],
			)
			.insert()
			.name
		)
		self.addCleanup(_drop_user, user)
		frappe.db.delete(preferences.DOCTYPE, {"user": user})
		if accounts is not None:
			name = usage.get_or_create_user_settings(user).name
			frappe.db.set_value(preferences.DOCTYPE, name, preferences.FIELD, _selection(accounts))
		frappe.db.commit()
		frappe.set_user(user)
		return user

	def save_armed(self) -> dict:
		with armed():
			try:
				return api_v2.set_preferences(**self.values)
			finally:
				frappe.db.rollback()

	def assert_saved(self, response: dict) -> None:
		self.assertEqual(response, {"ok": True, "data": self.values})

	def save_while_another_session_writes(self, moment: str):
		user = self.make_user(["Old account"])

		def write(*_args):
			_commit_elsewhere(
				f"UPDATE `{SETTINGS_TABLE}` SET {preferences.FIELD} = %s, modified = NOW(6) WHERE user = %s",
				(_selection(["Newest account"]), user),
			)

		real = usage.get_or_create_user_settings

		def read_then_write(name):
			doc = real(name)
			write()
			return doc

		self.require_company.side_effect = write if moment == "before the fresh view" else None
		reader = read_then_write if moment == "between the two reads" else real
		with armed(), patch.object(usage, "get_or_create_user_settings", reader):
			try:
				return api_v2.set_preferences(**self.values), _stored_selection(user)["accounts"]
			finally:
				frappe.db.rollback()

	def test_save_when_another_session_changed_the_row(self):
		def check(outcome):
			response, accounts = outcome
			self.assert_saved(response)
			self.assertEqual(accounts, ["Newest account"])

		for moment in ("before the fresh view", "between the two reads"):
			with self.subTest(moment):
				assert_fix_closes_race(self, lambda: self.save_while_another_session_writes(moment), check)

	def first_save_while_another_session_makes_the_row(self) -> dict:
		user = self.make_user()
		self.require_company.side_effect = lambda _company: _commit_elsewhere(
			f"INSERT INTO `{SETTINGS_TABLE}` (name, user, owner, creation, modified) "
			"VALUES (%s, %s, %s, NOW(6), NOW(6))",
			(user, user, user),
		)
		return self.save_armed()

	def test_first_save_when_another_session_made_the_row(self):
		assert_fix_closes_race(self, self.first_save_while_another_session_makes_the_row, self.assert_saved)

	def test_pending_write_is_not_committed(self):
		user = self.make_user([])
		marker = uuid4().hex
		with armed():
			frappe.db.set_value("User", user, "bio", marker)
			response = api_v2.set_preferences(**self.values)
			frappe.db.rollback()
		self.assert_saved(response)
		self.assertNotEqual(frappe.db.get_value("User", user, "bio"), marker)
		self.assertEqual(_stored_selection(user), json.loads(_selection([])))

	def test_error_after_the_fresh_view_keeps_the_envelope(self):
		user = self.make_user(["Old account"])
		for error in (frappe.ValidationError, frappe.PermissionError, frappe.QueryDeadlockError):
			with self.subTest(error.__name__), patch.object(prefs, "legacy_accounts", side_effect=error):
				with patch.object(txn, "fresh_snapshot", return_value=False):
					today = self.save_armed()
				with patch.object(txn, "fresh_snapshot", wraps=txn.fresh_snapshot) as fresh:
					response = self.save_armed()
				fresh.assert_any_call(owned=True)
				self.assertEqual(response, today)
				self.assertFalse(response["ok"])
				self.assertEqual(_stored_selection(user)["accounts"], ["Old account"])
