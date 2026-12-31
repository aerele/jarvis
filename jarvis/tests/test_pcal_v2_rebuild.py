# PLAN-QUESTION: A2 supplies the bench slot check and park count. A1 treats the bench as available
# and passes an observed bench park count through the waiting check when the caller supplies it.
# PLAN-QUESTION: The replay owns its commits in rebuild_flip.py. A1 saves its next sequence in a
# fenced checkpoint after the replay returns, before dispatch.
"""R1a-AC110: rebuild part 1 of the open-item index: start, phase 1, phase 2, site slot (design 4.2, 4.4, E-o;
plan T11, A3, A4, BN-15, BN-21, BN-22, BN-29).

A rebuild slice takes the writer lock, whose connection must see the Index State row, so the rows of these
tests are committed. They carry the `_JPC2_` prefix and the classes delete them in `tearDownClass`. No test
starts a worker: `frappe.enqueue` is replaced by a recorder.
"""

import itertools
import json
import logging
import re
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

import frappe
from frappe.utils import add_days, getdate, now_datetime

from jarvis import api_errors
from jarvis.payment_calendar.open_index import (
	bench_slots,
	build_summary,
	change_sources,
	delta,
	jobs,
	metrics,
	open_selector,
	rebuild,
	rebuild_flip,
	rebuild_reads,
	state,
	voucher_build,
	writer,
)
from jarvis.payment_calendar.open_index import keys as index_keys
from jarvis.payment_calendar.open_index import lock as lock_mod
from jarvis.payment_calendar.open_index.constants import (
	C2_DEAD_RESUMES_MAX,
	DEADLOCK_RETRIES,
	DOCTYPE_BOOK_MONTH,
	DOCTYPE_BUILD_SUMMARY,
	DOCTYPE_CANDIDATE,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
	DOCTYPE_STATE,
	INDEX_FORMAT,
	INVOICE_DOCTYPE,
	LARGE_REBUILD_ROWS,
	OPEN_DEAD_RESUMES_MAX,
	OPEN_UNIT_TARGET_MS,
	REBUILD_SLICE_S,
	SELECT_BUDGET_LOOKBACK_ROWS,
	SELECT_BUDGET_MS,
	SELECT_BUDGET_SHARE,
	SELECT_DEAD_RESUMES_MAX,
	SELECT_FIRST_UNIT_MS,
	SELECTOR_VERSION,
)
from jarvis.payment_calendar.open_index.lock import site_lock
from jarvis.payment_calendar.open_index.window import choose_window, is_outlier
from jarvis.payment_calendar.v2 import switches
from jarvis.tests.payment_calendar_acceptance_support import run_isolated
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_jobs_in_test import JobsInTest

_SUMMARY_ROWS = itertools.count(
	1
)  # the numbers of the summary rows that the tests write (`OpenOnlyBase.summary_row`)
_REAL_MODE = switches.open_selector_mode  # the reader of the key, before a test patches it
PREFIX = "_JPC2_"
ITEM_TABLE = f"tab{DOCTYPE_OPEN_ITEM}"
DAY_TABLE = f"tab{DOCTYPE_OPEN_DAY}"
OUTLIER_TABLE = f"tab{DOCTYPE_OUTLIER}"
STATE_TABLE = f"tab{DOCTYPE_STATE}"
MONTH_TABLE = f"tab{DOCTYPE_BOOK_MONTH}"
CANDIDATE_TABLE = f"tab{DOCTYPE_CANDIDATE}"
SUMMARY_TABLE = f"tab{DOCTYPE_BUILD_SUMMARY}"
NOW = datetime(2026, 12, 5, 12, 0, 0)
SI, PI = "Sales Invoice", "Purchase Invoice"


def _wipe(*companies: str) -> None:
	"""Remove every index row of the companies (committed)."""
	frappe.db.rollback()
	for company in companies:
		for table in (ITEM_TABLE, DAY_TABLE, OUTLIER_TABLE, MONTH_TABLE, CANDIDATE_TABLE, SUMMARY_TABLE):
			frappe.db.sql(f"DELETE FROM `{table}` WHERE company = %s", (company,))
		frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name = %s", (company,))
	frappe.db.commit()


def _state_row(company: str) -> state.IndexState:
	frappe.db.rollback()  # a new snapshot: the slice committed on the same connection, other writers elsewhere
	return state.get(company)


def _sql_set(company: str, **columns) -> None:
	assignments = ", ".join(f"`{name}` = %s" for name in columns)
	frappe.db.sql(f"UPDATE `{STATE_TABLE}` SET {assignments} WHERE name = %s", (*columns.values(), company))
	frappe.db.commit()


def _count(table: str, company: str, build_version: int | None = None) -> int:
	frappe.db.rollback()
	sql = f"SELECT COUNT(*) FROM `{table}` WHERE company = %s"
	values = [company]
	if build_version is not None:
		sql += " AND build_version = %s"
		values.append(build_version)
	return frappe.db.sql(sql, values)[0][0]


def _items(company: str, build_version: int) -> dict:
	frappe.db.rollback()
	rows = frappe.db.sql(
		f"SELECT name, row_hash FROM `{ITEM_TABLE}` WHERE company = %s AND build_version = %s",
		(company, build_version),
	)
	return dict(rows)


def _signature(company: str, build_version: int) -> list:
	"""The rows of a build without their names (a name holds the build version): two builds compare equal."""
	frappe.db.rollback()
	return sorted(
		frappe.db.sql(
			f"SELECT voucher_type, voucher_no, account, party, term_idx, kind, IFNULL(adjustment_kind, ''), row_hash "
			f"FROM `{ITEM_TABLE}` WHERE company = %s AND build_version = %s",
			(company, build_version),
		)
	)


def _summary(company: str, build_version: int) -> dict | None:
	"""The Build Summary row of a flipped build, its JSON columns parsed; None when the flip wrote none."""
	frappe.db.rollback()
	row = frappe.db.get_value(
		DOCTYPE_BUILD_SUMMARY,
		{"company": company, "build_version": build_version},
		["verdict", "counters", "sample", "selector_version", "mode_frozen", "mode_effective", "flipped_at"],
		as_dict=True,
	)
	if row is None:
		return None
	return {**row, "counters": json.loads(row.counters), "sample": json.loads(row.sample or "[]")}


def _outliers(company: str, build_version: int) -> set:
	frappe.db.rollback()
	rows = frappe.db.sql(
		f"SELECT side, invoice, term_idx FROM `{OUTLIER_TABLE}` WHERE company = %s AND build_version = %s",
		(company, build_version),
	)
	return {tuple(row) for row in rows}


def _terms_of(company: str, doctype: str):
	"""(invoice, idx, due date, posting date) of every K-44 term, from the documents themselves (4.4, BN-21)."""
	for name in frappe.get_all(doctype, {"company": company, "docstatus": 1}, pluck="name", order_by="name"):
		doc = frappe.get_doc(doctype, name)
		rounded = doc.rounding_adjustment and doc.rounded_total
		total = doc.rounded_total if rounded else doc.grand_total
		internal = doc.get("is_internal_customer") or doc.get("is_internal_supplier")
		if not total or (internal and (doc.represents_company or "") == company):
			continue
		posting = getdate(doc.posting_date)
		schedule = [] if doc.is_return else [row for row in doc.payment_schedule if row.due_date]
		if schedule:
			for row in schedule:
				yield name, row.idx, getdate(row.due_date), posting
		elif doc.is_return or not doc.payment_schedule:
			due = posting if doc.is_return else getdate(doc.due_date or doc.posting_date)
			yield name, 0, due, posting


def _lags(company: str, doctype: str) -> Counter:
	return Counter((due - posting).days for _, _, due, posting in _terms_of(company, doctype))


def _expected_window(company: str, side: str):
	counts = _lags(company, INVOICE_DOCTYPE[side])
	return choose_window(counts) if counts else None


def _expected_outliers(company: str, side: str) -> set:
	window = _expected_window(company, side)
	if window is None:
		return set()
	return {
		(side, name, idx)
		for name, idx, due, posting in _terms_of(company, INVOICE_DOCTYPE[side])
		if is_outlier((due - posting).days, *window)
	}


class RebuildBase(JobsInTest, TestCase):
	"""One committed fixture company per class; every test starts from no index rows."""

	prefix_tag = "base"
	selector_default: str | None = "shadow"  # the key of a build without a key; None: the real default (`on`)
	fx: V2Fixtures

	@classmethod
	def setUpClass(cls) -> None:
		require_calendar_test_site()
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.extra_companies: set[str] = set()
		cls.fx = V2Fixtures(f"{PREFIX}{cls.prefix_tag}{uuid4().hex[:8]}")
		cls.company = cls.fx.company
		cls.build_data()
		frappe.db.commit()

	@classmethod
	def build_data(cls) -> None:  # pragma: no cover - overridden
		pass

	@classmethod
	def tearDownClass(cls) -> None:
		frappe.db.rollback()
		_wipe(cls.company, *cls.extra_companies)
		cls.fx.cleanup()
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self) -> None:
		super().setUp()
		_wipe(self.company, *self.extra_companies)
		self.enqueue = MagicMock(return_value="job")
		if (
			self.selector_default
		):  # most cases are about a build, not about its open pass: they run as `shadow`
			self.enterContext(
				patch.object(switches.constants, "OPEN_SELECTOR_DEFAULT", self.selector_default)
			)
		for patcher in (
			patch.object(frappe, "enqueue", self.enqueue),
			patch.object(rebuild, "SLOT_RETRY_S", 0),
			patch.object(lock_mod, "LOCK_TIMEOUT_S", 0),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def tearDown(self) -> None:
		frappe.db.rollback()

	# --- helpers --------------------------------------------------------------------------------------

	def started(self, company=None, reason="first_fill") -> state.IndexState:
		"""Start a rebuild (first fill) and return the state."""
		company = company or self.company
		self.assertTrue(rebuild.start_rebuild(company, reason))
		return _state_row(company)

	def phase(self, company=None) -> str | None:
		return (_state_row(company or self.company).rebuild_checkpoint or {}).get("phase")

	def slice_once(self, company=None, **patches) -> str:
		"""One slice that runs a single unit (the budget is zero) and returns its outcome."""
		company = company or self.company
		with patch.object(rebuild, "REBUILD_SLICE_S", 0):
			return frappe.get_attr(jobs.METHODS["rebuild"])(
				company, build_version=_state_row(company).building_version
			)

	def run_until(self, phase: str, company=None, limit: int = 400) -> state.IndexState:
		"""Unit-sized slices until the checkpoint reads `phase`."""
		company = company or self.company
		for _ in range(limit):
			if self.phase(company) == phase:
				return _state_row(company)
			outcome = self.slice_once(company)
			self.assertIn(outcome, (rebuild.CONTINUE, rebuild.REPLAY), outcome)
		self.fail(f"phase {phase!r} not reached")

	def run_past_select(self, company=None) -> state.IndexState:
		"""Run to the first unit of the full pass: phase `invoices`, the selector step (if any) done."""
		company = company or self.company
		row = self.run_until("invoices", company)
		for _ in range(400):
			if (row.rebuild_checkpoint.get("select") or {"done": True})["done"]:
				return row
			self.assertEqual(self.slice_once(company), rebuild.CONTINUE)
			row = _state_row(company)
		self.fail("the selector did not finish")

	def run_full(self, company=None) -> state.IndexState:
		"""Whole slices (the real budget) until the rebuild waits for the replay."""
		company = company or self.company
		for _ in range(10):
			outcome = frappe.get_attr(jobs.METHODS["rebuild"])(
				company, build_version=_state_row(company).building_version
			)
			if outcome == rebuild.REPLAY:
				return _state_row(company)
			self.assertEqual(outcome, rebuild.CONTINUE)
		self.fail("the rebuild did not reach the replay")

	def run_to_flip(self, company=None, limit: int = 40) -> state.IndexState:
		"""Whole slices (the real budget) from where the build stands until the flip; return the state after it."""
		company = company or self.company
		for _ in range(limit):
			outcome = rebuild.run_rebuild_slice(company, _state_row(company).building_version)
			if outcome == rebuild.FLIPPED:
				return _state_row(company)
			self.assertIn(outcome, (rebuild.CONTINUE, rebuild.REPLAY), outcome)
		self.fail("the rebuild did not flip")

	def other_company(self) -> str:
		company = f"{PREFIX}slot{uuid4().hex[:10]}"
		self.extra_companies.add(company)
		with patch.object(
			state, "company_exists", return_value=True
		):  # a phantom company: no Company document
			state.create(company)
		frappe.db.commit()
		return company


class RebuildStartCase(RebuildBase):
	prefix_tag = "start"

	@classmethod
	def build_data(cls) -> None:
		cls.invoice = cls.fx.invoice(amount=100, terms=2)

	def test_fixture_imports_resolve(self):
		self.assertTrue(frappe.db.exists("Company", self.company))
		self.assertTrue(frappe.db.exists(SI, self.invoice.name))
		self.assertTrue(callable(rebuild.start_rebuild) and callable(rebuild.run_rebuild_slice))

	def test_first_fill_creates_state_and_building_version(self):
		self.assertIsNone(_state_row(self.company))
		version = rebuild.start_rebuild(self.company, "first_fill")
		row = _state_row(self.company)
		self.assertTrue(0 < version < 2**62)
		self.assertEqual(row.building_version, version)
		self.assertEqual(row.build_version, 0)  # the current build is untouched
		self.assertEqual(row.rebuild_reason, "first_fill")
		self.assertEqual(row.rebuild_checkpoint["phase"], "hist")
		self.assertEqual(row.building_window_set, 0)
		self.assertIsNotNone(row.building_started)
		self.assertIsNotNone(row.building_heartbeat)
		self.assertEqual(_count(ITEM_TABLE, self.company), 0)  # nothing read yet: the start only records

	def test_precision_rebuild_keeps_the_precisions_in_its_checkpoint(self):
		state.create(self.company)
		frappe.db.commit()
		self.assertTrue(rebuild.start_rebuild(self.company, "precision"))
		row = _state_row(self.company)
		self.assertEqual(row.rebuild_reason, "precision")
		self.assertEqual(row.rebuild_checkpoint["precisions"], state.precisions(self.company))

	def test_missing_company_starts_nothing_and_alerts_nothing(self):
		"""SEC-m3: a company that is no Company document has no state; the start ends clean."""
		ghost = f"{PREFIX}ghost{uuid4().hex[:8]}"
		with patch.object(rebuild.metrics, "queue_alert") as alert:
			self.assertIsNone(rebuild.start_rebuild(ghost, "first_fill"))
			self.assertIsNone(rebuild.start_if_needed(ghost))
		alert.assert_not_called()
		self.enqueue.assert_not_called()
		self.assertIsNone(_state_row(ghost))

	def test_start_queues_the_first_slice(self):
		version = rebuild.start_rebuild(self.company, "first_fill")
		self.enqueue.assert_called_once()
		args, kwargs = self.enqueue.call_args
		self.assertTrue(args[0].endswith(".job_entries.job_rebuild_slice"))
		self.assertEqual(kwargs["company"], self.company)
		self.assertEqual(kwargs["build_version"], version)

	def test_first_fill_start_wm_is_site_max_capped(self):
		site_max = {
			"ple": NOW + timedelta(days=1),  # a clock in the future: capped to now
			"invoice": NOW - timedelta(hours=1),
			"unreconcile": None,  # an empty table: now
			"ral": NOW - timedelta(minutes=5),
		}
		calls = []

		def fake(source):
			calls.append(source)
			return site_max[source]

		with (
			patch.object(rebuild, "now_datetime", return_value=NOW),
			patch.object(change_sources, "site_max_change", side_effect=fake),
		):
			self.started()
		row = _state_row(self.company)
		self.assertEqual(sorted(calls), sorted(site_max))
		self.assertEqual(rebuild.start_watermark(row, "ple"), NOW)
		self.assertEqual(rebuild.start_watermark(row, "invoice"), NOW - timedelta(hours=1))
		self.assertEqual(rebuild.start_watermark(row, "unreconcile"), NOW)
		self.assertEqual(rebuild.start_watermark(row, "ral"), NOW - timedelta(minutes=5))

	def test_start_watermark_accessor(self):
		self.assertIsNone(rebuild.start_watermark(state.IndexState(building_version=0), "ple"))
		row = self.started()
		self.assertIsInstance(rebuild.start_watermark(row, "ple"), datetime)
		self.assertIsNone(rebuild.start_watermark(row, "no_such_source"))
		# after a flip the building version is 0 again (T12): no watermark
		row.building_version = 0
		self.assertIsNone(rebuild.start_watermark(row, "ple"))

	def test_start_is_noop_while_building(self):
		first = rebuild.start_rebuild(self.company, "first_fill")
		self.enqueue.reset_mock()
		self.assertIsNone(rebuild.start_rebuild(self.company, "format"))
		row = _state_row(self.company)
		self.assertEqual(row.building_version, first)
		self.assertEqual(row.rebuild_reason, "first_fill")
		self.enqueue.assert_not_called()

	def test_unknown_reason_refused_and_missing_state_not_created(self):
		with self.assertRaises(ValueError):
			rebuild.start_rebuild(self.company, "because")
		# only a first fill makes the state: a rebuild of nothing is not started
		self.assertIsNone(rebuild.start_rebuild(self.company, "threshold"))
		self.assertIsNone(_state_row(self.company))

	def test_lock_param_reuses_the_held_lock(self):
		state.create(self.company)
		frappe.db.commit()
		with (
			lock_mod.writer_lock(self.company) as held,
			patch.object(lock_mod, "writer_lock", side_effect=AssertionError("a second grant")),
		):
			self.assertTrue(rebuild.start_rebuild(self.company, "threshold", lock=held))
		self.assertEqual(_state_row(self.company).rebuild_reason, "threshold")

	def test_format_change_starts_rebuild(self):
		state.create(self.company)
		_sql_set(self.company, index_format="pcal-index-0", build_version=7)
		self.assertEqual(state.rebuild_reason(_state_row(self.company)), "format")
		version = rebuild.start_if_needed(self.company)
		row = _state_row(self.company)
		self.assertEqual(row.building_version, version)
		self.assertEqual(row.rebuild_reason, "format")
		self.assertEqual(row.build_version, 7)  # the old build keeps serving

	def test_periodic_reason_keeps_current_build_until_flip(self):
		state.create(self.company)
		_sql_set(self.company, build_version=7)
		version = rebuild.start_rebuild(self.company, "periodic")
		row = _state_row(self.company)
		self.assertEqual(row.building_version, version)
		self.assertEqual(row.rebuild_reason, "periodic")
		self.assertEqual(row.build_version, 7)

	def test_same_format_no_rebuild(self):
		state.create(self.company)
		_sql_set(self.company, build_version=7)
		row = _state_row(self.company)
		self.assertEqual(row.index_format, INDEX_FORMAT)
		self.assertIsNone(rebuild.start_if_needed(self.company))
		self.assertEqual(_state_row(self.company).building_version, 0)
		self.enqueue.assert_not_called()

	def test_stale_job_is_noop(self):
		row = self.started()
		self.enqueue.reset_mock()
		self.assertEqual(rebuild.run_rebuild_slice(self.company, row.building_version + 1), rebuild.STALE)
		self.assertEqual(_state_row(self.company).rebuild_checkpoint, row.rebuild_checkpoint)
		self.enqueue.assert_not_called()

	def test_slice_over_budget_queues_the_next_slice(self):
		row = self.started()
		self.enqueue.reset_mock()
		first_id = rebuild.pending_job_id(row)

		def record(*args, **kwargs):
			committed = _state_row(self.company)
			self.assertEqual(committed.rebuild_checkpoint["slice_seq"], 1)
			self.assertEqual(kwargs["job_id"], f"{first_id}:1")
			return "job"

		self.enqueue.side_effect = record
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.enqueue.assert_called_once()
		self.assertEqual(self.enqueue.call_args.kwargs["build_version"], row.building_version)

	def test_busy_lock_requeues(self):
		self.started()
		self.enqueue.reset_mock()
		with lock_mod.writer_lock(self.company):
			self.assertEqual(self.slice_once(), rebuild.BUSY)
		self.enqueue.assert_called_once()

	def test_busy_rq_slice_requeues_same_checkpoint_without_charging_resume(self):
		row = self.started()
		running_id = rebuild.pending_job_id(row)
		queued = self.enqueue.call_args.kwargs
		self.addCleanup(
			frappe.cache.execute_command,
			"DEL",
			index_keys.key(self.company, "rebuild_busy", row.building_version, 0),
		)
		with lock_mod.writer_lock(self.company):
			for _ in range(rebuild.RESUME_CAP + 1):
				self.enqueue.reset_mock()
				with patch.object(
					jobs, "get_current_job", return_value=MagicMock(id=jobs.create_job_id(running_id))
				):
					self.assertEqual(
						rebuild.run_rebuild_slice(
							self.company, row.building_version, slice_seq=queued["slice_seq"]
						),
						rebuild.BUSY,
					)
				self.enqueue.assert_called_once()
				queued = self.enqueue.call_args.kwargs
				self.assertNotEqual(queued["job_id"], running_id)
				self.assertEqual(queued["slice_seq"], 0)
				running_id = queued["job_id"]

		_sql_set(self.company, building_heartbeat=now_datetime() - timedelta(minutes=10))
		current = _state_row(self.company)
		self.assertEqual(rebuild.pending_job_id(current), running_id)
		self.assertEqual(current.rebuild_checkpoint, row.rebuild_checkpoint)
		with patch.object(
			jobs, "chain_job_status", side_effect=lambda id_: "queued" if id_ == running_id else None
		):
			self.assertFalse(rebuild.resume_if_dead(self.company, current))
		with patch.object(rebuild, "REBUILD_SLICE_S", 0):
			self.assertEqual(
				rebuild.run_rebuild_slice(self.company, row.building_version, slice_seq=queued["slice_seq"]),
				rebuild.CONTINUE,
			)

	def test_failed_chunk_keeps_building_and_alerts(self):
		self.started()
		self.run_past_select()
		before = _state_row(self.company)
		self.enqueue.reset_mock()
		with (
			patch.object(writer, "apply", side_effect=RuntimeError("boom")),
			patch.object(rebuild.metrics, "queue_alert") as alert,
		):
			self.assertEqual(self.slice_once(), rebuild.FAILED)
		alert.assert_called_once()
		self.assertEqual(alert.call_args.args[0], "rebuild_failed")
		self.assertNotIn(self.company, alert.call_args.args[2])
		after = _state_row(self.company)
		self.assertEqual(after.building_version, before.building_version)
		self.assertEqual(
			after.rebuild_checkpoint, before.rebuild_checkpoint
		)  # no progress was lost or invented
		self.assertEqual((after.error_code, after.last_rebuild_outcome), ("RuntimeError@invoices", "failed"))
		self.enqueue.assert_not_called()  # a deterministic failure must not loop

	def test_conflict_once_still_commits_the_unit(self):
		"""COR-M1: a deadlock in the unit runs it again from the committed checkpoint; the chain goes on."""
		self.started()
		self.run_past_select()
		before = _state_row(self.company)
		real, calls = writer.apply, []

		def conflict_once(*args, **kwargs):
			calls.append(1)
			if len(calls) == 1:
				frappe.db.rollback()
				raise writer.WriteConflict("deadlock")
			return real(*args, **kwargs)

		with patch.object(writer, "apply", conflict_once), patch.object(writer, "_BACKOFF_S", 0):
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		after = _state_row(self.company)
		self.assertGreaterEqual(len(calls), 2)
		self.assertGreater(after.rebuild_checkpoint["done"], before.rebuild_checkpoint["done"])
		self.assertIsNone(after.error_code)

	def test_conflict_every_time_fails_and_records_it(self):
		"""OPS-M1: after the retries the failure is in the state, with class and phase."""
		self.started()
		self.run_past_select()
		before = _state_row(self.company)
		self.enqueue.reset_mock()

		def conflict(*args, **kwargs):
			frappe.db.rollback()
			raise writer.WriteConflict("deadlock")

		with (
			patch.object(writer, "apply", side_effect=conflict) as apply,
			patch.object(writer, "_BACKOFF_S", 0),
			patch.object(rebuild.metrics, "queue_alert") as alert,
		):
			self.assertEqual(self.slice_once(), rebuild.FAILED)
		self.assertEqual(apply.call_count, DEADLOCK_RETRIES + 1)
		after = _state_row(self.company)
		self.assertEqual(after.error_code, "WriteConflict@invoices")
		self.assertEqual(after.last_rebuild_outcome, "failed")
		self.assertEqual(after.rebuild_checkpoint, before.rebuild_checkpoint)
		message = alert.call_args.args[2]
		self.assertIn("class=WriteConflict", message)
		self.assertIn("phase=invoices", message)
		self.assertIn(f"build_version={before.building_version}", message)
		self.assertEqual(
			alert.call_args.args[3], before.building_version
		)  # a new build is not hidden (OPS-m8)
		self.enqueue.assert_not_called()

	def test_failure_traceback_goes_to_the_file_log_only(self):
		self.started()
		self.run_past_select()
		with (
			patch.object(writer, "apply", side_effect=RuntimeError("boom")),
			patch.object(frappe, "logger") as logger,
		):
			self.slice_once()
		calls = logger.return_value.warning.call_args_list
		[error] = [call.kwargs["exc_info"] for call in calls if call.kwargs.get("exc_info")]
		self.assertIsInstance(error, RuntimeError)

	def test_propagating_error_is_alerted_before_the_raise(self):
		"""OPS-M2: a timeout or a lost connection ends the chain: queue the alert, then re-raise."""
		self.started()
		self.run_until("invoices")
		with (
			patch.object(rebuild._Slice, "_loop", side_effect=frappe.QueryTimeoutError("slow")),
			patch.object(rebuild.metrics, "queue_alert") as alert,
		):
			with self.assertRaises(frappe.QueryTimeoutError):
				self.slice_once()
		alert.assert_called_once()
		self.assertEqual(alert.call_args.args[0], "rebuild_failed")
		self.assertIn("class=QueryTimeoutError", alert.call_args.args[2])

	def test_refused_enqueue_is_alerted_at_start_and_at_slice_end(self):
		"""RES-M1: a False from the queue is never ignored."""
		self.enqueue.return_value = None  # frappe.enqueue returns None when the queue refuses
		with patch.object(rebuild.metrics, "queue_alert") as alert:
			version = rebuild.start_rebuild(self.company, "first_fill")
			self.assertTrue(version)
			self.assertIn("class=EnqueueRefused where=start", alert.call_args.args[2])
			alert.reset_mock()
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertIn("class=EnqueueRefused where=slice", alert.call_args.args[2])


class ResumeCase(RebuildBase):
	prefix_tag = "resu"

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)

	def test_not_building_is_not_resumed(self):
		state.create(self.company)
		frappe.db.commit()
		self.assertFalse(rebuild.resume_if_dead(self.company))
		self.assertFalse(rebuild.resume_if_dead("_JPC2_no_such_company"))
		self.enqueue.assert_not_called()

	def test_live_heartbeat_is_not_resumed(self):
		self.started()
		self.enqueue.reset_mock()
		self.assertFalse(rebuild.resume_if_dead(self.company))
		_sql_set(self.company, building_heartbeat=now_datetime() - timedelta(seconds=REBUILD_SLICE_S))
		self.assertFalse(rebuild.resume_if_dead(self.company))
		self.enqueue.assert_not_called()

	def test_stale_heartbeat_requeues_the_slice(self):
		version = self.started().building_version
		self.enqueue.reset_mock()
		_sql_set(
			self.company, building_heartbeat=now_datetime() - timedelta(seconds=2 * REBUILD_SLICE_S + 60)
		)
		self.assertTrue(rebuild.resume_if_dead(self.company))
		self.assertEqual(self.enqueue.call_args.kwargs["build_version"], version)
		self.enqueue.reset_mock()
		self.enqueue.return_value = None  # deduplicated: a live job exists
		self.assertFalse(rebuild.resume_if_dead(self.company))

	def test_slice_queued_10_min_is_not_dead_no_resume(self):
		row = self.started()
		checkpoint = {**row.rebuild_checkpoint, "slice_seq": 1}
		_sql_set(
			self.company,
			rebuild_checkpoint=json.dumps(checkpoint),
			building_heartbeat=now_datetime() - timedelta(minutes=10),
		)
		self.enqueue.reset_mock()
		row = _state_row(self.company)
		for status in ("queued", "started", "unknown"):
			with self.subTest(status=status), patch.object(jobs, "chain_job_status", return_value=status):
				self.assertTrue(rebuild.chain_alive(row))
				self.assertFalse(rebuild.resume_if_dead(self.company, row))
		self.assertEqual(_state_row(self.company).rebuild_checkpoint, checkpoint)
		self.enqueue.assert_not_called()

	def test_lost_continuation_is_dead_and_resumed(self):
		row = self.started()
		_sql_set(
			self.company,
			rebuild_checkpoint=json.dumps({**row.rebuild_checkpoint, "slice_seq": 3}),
			building_heartbeat=now_datetime() - timedelta(minutes=10),
		)
		self.enqueue.reset_mock()
		row = _state_row(self.company)
		with patch.object(jobs, "get_job", return_value=None):
			self.assertTrue(rebuild.is_dead(row))
			self.assertTrue(rebuild.resume_if_dead(self.company, row))
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], rebuild.pending_job_id(row))
		self.assertEqual(_state_row(self.company).rebuild_checkpoint["resumes"], 1)

	def test_resume_cap_failed_build_retried_after_backoff(self):
		row = self.started()
		now = now_datetime()
		self._cap(row, now)
		self.enqueue.reset_mock()
		with patch.object(rebuild, "now_datetime", return_value=now + timedelta(hours=5, minutes=59)):
			self.assertFalse(rebuild.retry_failed(self.company, _state_row(self.company)))
		self.enqueue.assert_not_called()
		due = now + timedelta(hours=6)
		with (
			patch.object(rebuild, "now_datetime", return_value=due),
			patch.object(rebuild.metrics, "queue_alert") as alert,
		):
			self.assertTrue(rebuild.retry_failed(self.company, _state_row(self.company)))
		row = _state_row(self.company)
		self.assertEqual(row.rebuild_checkpoint["resumes"], 0)
		self.assertEqual(row.rebuild_checkpoint["auto_retry_at"], due.isoformat())
		self.assertEqual(row.building_heartbeat, due)
		self.assertIn("reason=auto_retry", alert.call_args.args[2])
		self.enqueue.assert_called_once()

	def test_auto_retry_at_most_once_a_day(self):
		row = self.started()
		now = now_datetime()
		self._cap(row, now - timedelta(hours=6), auto_retry_at=(now - timedelta(hours=23)).isoformat())
		self.enqueue.reset_mock()
		with patch.object(rebuild, "now_datetime", return_value=now):
			self.assertFalse(rebuild.retry_failed(self.company, _state_row(self.company)))
		self.enqueue.assert_not_called()

	def _cap(self, row, failed_at, **checkpoint):
		_sql_set(
			self.company,
			last_rebuild_outcome="failed",
			error_code="ResumeCap",
			building_heartbeat=failed_at - timedelta(minutes=10),
			rebuild_checkpoint=json.dumps(
				{
					**row.rebuild_checkpoint,
					"resumes": rebuild.RESUME_CAP,
					"resume_failed_at": failed_at.isoformat(),
					**checkpoint,
				}
			),
		)

	def test_resume_is_capped_per_build(self):
		"""A failure that repeats is not queued for ever: three resumes, then failed state and one alert."""
		version = self.started().building_version
		self.enqueue.reset_mock()
		for count in range(1, rebuild.RESUME_CAP + 1):
			_sql_set(self.company, building_heartbeat=now_datetime() - timedelta(seconds=3 * REBUILD_SLICE_S))
			self.assertTrue(rebuild.resume_if_dead(self.company))
			self.assertEqual(_state_row(self.company).rebuild_checkpoint["resumes"], count)
		self.assertEqual(self.enqueue.call_count, rebuild.RESUME_CAP)
		self.enqueue.reset_mock()
		_sql_set(self.company, building_heartbeat=now_datetime() - timedelta(seconds=3 * REBUILD_SLICE_S))
		with patch.object(rebuild.metrics, "queue_alert") as alert:
			self.assertFalse(rebuild.resume_if_dead(self.company))
		self.enqueue.assert_not_called()
		row = _state_row(self.company)
		self.assertEqual((row.building_version, row.last_rebuild_outcome), (version, "failed"))
		self.assertEqual(row.error_code, "ResumeCap")
		self.assertIn("reason=resume_cap", alert.call_args.args[2])

	def test_start_if_needed_resumes_a_dead_chain(self):
		version = self.started().building_version
		self.enqueue.reset_mock()
		self.assertIsNone(rebuild.start_if_needed(self.company))  # fresh heartbeat: left alone
		self.enqueue.assert_not_called()
		_sql_set(self.company, building_heartbeat=now_datetime() - timedelta(seconds=3 * REBUILD_SLICE_S))
		self.assertIsNone(rebuild.start_if_needed(self.company))
		self.assertEqual(self.enqueue.call_args.kwargs["build_version"], version)


class FirstFillCase(RebuildBase):
	prefix_tag = "fill"

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		cls.si1 = fx.invoice(amount=100, terms=2)  # lags 10 and 20
		fx.payment_entry(cls.si1, amount=25, term=f"{fx.prefix}-Term-1")
		cls.si2 = fx.invoice(terms=0, posting_date=add_days(fx.today, -30))  # term 0, lag 10
		cls.note = fx.credit_note(cls.si2, amount=20)  # a return: term 0, lag 0
		cls.far = fx.invoice(terms=0, due_date=add_days(fx.today, 600))  # term 0, lag 600: an outlier
		cls.pi1 = fx.invoice(side="Payable", terms=2)
		cls.advance = fx.advance()
		fx.journal_entry()
		fx.payment_entry(side="Receivable", amount=40)  # unallocated payment

	def test_phase1_window_and_outliers_in_building(self):
		row = self.started()
		version = row.building_version
		row = self.run_until("invoices")
		self.assertEqual(row.building_window_set, 1)
		self.assertEqual(
			(row.building_lmin_receivable, row.building_lmax_receivable),
			_expected_window(self.company, "Receivable"),
		)
		self.assertEqual(
			(row.building_lmin_payable, row.building_lmax_payable), _expected_window(self.company, "Payable")
		)
		self.assertEqual(row.build_version, 0)  # a first fill: the current window stays unset
		self.assertEqual(row.window_set, 0)
		expected = _expected_outliers(self.company, "Receivable") | _expected_outliers(
			self.company, "Payable"
		)
		# the fixture does contain an outlier (ERPNext gives the no-terms invoice one schedule row, idx 1)
		self.assertIn(self.far.name, {invoice for _, invoice, _ in expected})
		self.assertEqual(_outliers(self.company, version), expected)
		self.assertEqual(_count(ITEM_TABLE, self.company), 0)  # phase 1 writes no open rows
		self.assertEqual(_count(OUTLIER_TABLE, self.company, 0), 0)  # nothing in the current build

	def test_window_unknown_until_phase1(self):
		self.started()
		for _ in range(400):
			row = _state_row(self.company)
			phase = row.rebuild_checkpoint["phase"]
			if phase in ("invoices", "others", "replay"):
				self.assertEqual(row.building_window_set, 1, phase)
				break
			# A3: the window and its outliers become visible together, at the end of phase 1.
			self.assertEqual(row.building_window_set, 0, phase)
			self.assertEqual((row.building_lmin_receivable, row.building_lmax_receivable), (0, 0), phase)
			self.assertEqual(voucher_build.window_of(row, building=True), {})
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		else:
			self.fail("phase 1 did not finish")

	def test_first_fill_builds_index_equal_to_reconcile(self):
		"""The oracle is a direct `voucher_build.build` of every voucher found in the documents themselves.

		The enumeration of vouchers is what a rebuild adds; the reconcile (T9) is compared in T15."""
		version = self.started().building_version
		row = self.run_full()
		self.assertEqual(row.rebuild_checkpoint["phase"], "replay")
		window = voucher_build.window_of(row, building=True)
		keys = set(frappe.get_all(SI, {"company": self.company, "docstatus": 1}, pluck="name"))
		pending = {(SI, name) for name in keys}
		pending |= {
			(PI, name) for name in frappe.get_all(PI, {"company": self.company, "docstatus": 1}, pluck="name")
		}
		pending |= {
			(voucher_type, name)
			for voucher_type, name in frappe.db.sql(
				"SELECT DISTINCT voucher_type, voucher_no FROM `tabPayment Ledger Entry` "
				"WHERE company = %s AND delinked = 0 AND voucher_type NOT IN ('Sales Invoice', 'Purchase Invoice')",
				(self.company,),
			)
		}
		expected_items, expected_outliers = {}, set()
		while pending:
			closure = voucher_build.closure(self.company, version, pending)
			result = voucher_build.build(self.company, version, closure.batch, window)
			expected_items.update({item["name"]: item["row_hash"] for item in result.items})
			expected_outliers |= {(o["side"], o["invoice"], o["term_idx"]) for o in result.outliers}
			pending = set(closure.overflow)
		self.assertGreater(len(expected_items), 8)
		self.assertEqual(_items(self.company, version), expected_items)
		self.assertEqual(_outliers(self.company, version), expected_outliers)
		# the amounts are the documents' own: a part payment of 25 leaves 75 open on the first invoice
		open_si1 = frappe.db.sql(
			f"SELECT SUM(open_company) FROM `{ITEM_TABLE}` WHERE company = %s AND build_version = %s "
			"AND voucher_no = %s AND kind = 'term'",
			(self.company, version, self.si1.name),
		)[0][0]
		self.assertEqual(open_si1, frappe.db.get_value(SI, self.si1.name, "outstanding_amount"))
		self.assertEqual(row.rebuild_checkpoint["rows"], len(expected_items))
		self.assertEqual(row.build_version, 0)  # the flip is T12's
		self.assertEqual(_count(ITEM_TABLE, self.company, 0), 0)

	def test_resume_from_checkpoint_after_kill(self):
		with patch.object(rebuild_reads, "PAGE_SIZE", 1):
			version = self.started().building_version
			self.run_full()
			clean = _signature(self.company, version)
			self.assertTrue(clean)
			_wipe(self.company)
			version = self.started().building_version
			self.run_until("invoices")
			for _ in range(3):  # a few whole chunks are committed
				self.assertEqual(self.slice_once(), rebuild.CONTINUE)
			committed = _items(self.company, version)
			checkpoint = _state_row(self.company).rebuild_checkpoint
			real_apply = writer.apply

			def apply_then_die(*args, **kwargs):
				real_apply(*args, **kwargs)  # the rows of this chunk are written, the commit never comes
				raise RuntimeError("killed")

			with patch.object(writer, "apply", apply_then_die):
				self.assertEqual(self.slice_once(), rebuild.FAILED)
			self.assertEqual(_items(self.company, version), committed)  # the dead chunk left no rows
			self.assertEqual(_state_row(self.company).rebuild_checkpoint, checkpoint)  # and no progress
			self.run_full()
		self.assertEqual(_signature(self.company, version), clean)

	def test_chunk_holds_whole_vouchers(self):
		calls = []
		real_apply = writer.apply

		def spy(lock, company, build_version, result):
			calls.append(set(result.voucher_keys))
			return real_apply(lock, company, build_version, result)

		with patch.object(rebuild_reads, "PAGE_SIZE", 1), patch.object(writer, "apply", spy):
			self.started()
			self.run_full()
		note, original = (SI, self.note.name), (SI, self.si2.name)
		with_note = [keys for keys in calls if note in keys]
		self.assertTrue(with_note)
		for keys in with_note:
			self.assertIn(original, keys)  # a credit note never goes without the invoice it folds onto
		self.assertGreater(len(calls), 5)  # the page size of 1 made many chunks

	def test_progress_reports_phase_and_counts(self):
		self.assertEqual(rebuild.progress(state.IndexState(building_version=0))["phase"], None)
		self.started()
		row = self.run_until("others")
		progress = rebuild.progress(row)
		self.assertEqual(progress["phase"], "others")
		invoices = sum(
			frappe.db.count(doctype, {"company": self.company, "docstatus": 1}) for doctype in (SI, PI)
		)
		self.assertEqual(progress["total"], invoices)
		self.assertGreaterEqual(progress["done"], invoices)  # a closure may build an invoice twice


class ReportFormatRebuildCase(RebuildBase):
	prefix_tag = "reportformat"

	def test_old_format_flips_without_receivable_employee_rows(self):
		from jarvis.tests.pcal_v2_hr_fixtures import advance_settled_claim, employee

		claim, _ = advance_settled_claim(self.fx, employee(self.fx))
		state.create(self.company)
		_sql_set(self.company, index_format="pcal-index-1", build_version=7)
		self.assertEqual(state.rebuild_reason(_state_row(self.company)), "format")
		version = rebuild.start_if_needed(self.company)
		self.assertTrue(version)
		self.assertEqual(_state_row(self.company).build_version, 7)
		self.run_full()
		self.assertEqual(rebuild.run_rebuild_slice(self.company, version), rebuild.FLIPPED)
		current = _state_row(self.company)
		self.assertEqual((current.build_version, current.index_format), (version, "pcal-index-2"))
		filters = {"company": self.company, "build_version": version, "voucher_no": claim}
		self.assertTrue(frappe.db.exists(DOCTYPE_OPEN_ITEM, {**filters, "side": "Payable"}))
		self.assertFalse(
			frappe.db.exists(
				DOCTYPE_OPEN_ITEM,
				{
					"company": self.company,
					"build_version": version,
					"side": "Receivable",
					"party_type": "Employee",
				},
			)
		)


class EmptySideCase(RebuildBase):
	"""Only sales invoices: the payable side is empty (BN-15). The K-44 cases sit here too."""

	prefix_tag = "empty"

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		for _ in range(5):
			fx.invoice(terms=0)  # lag 10
		cls.k48 = fx.k48_invoices(side="Receivable")
		# Every K-44 case gets a lag no other invoice has. A non-K-44 invoice must stay out of the window input.
		for invoice in cls.k48.values():
			late = add_days(invoice.posting_date, 900)
			frappe.db.set_value(SI, invoice.name, "due_date", late)
			# ERPNext gives even a no-terms invoice one schedule row: it holds the due date the rule reads
			frappe.db.set_value("Payment Schedule", {"parent": invoice.name}, "due_date", late)

	def test_empty_payable_side_ready_without_window(self):
		self.started()
		with patch.object(rebuild_reads, "choose_window", wraps=choose_window) as chosen:
			row = self.run_until("invoices")
		for call in chosen.call_args_list:
			self.assertTrue(call.args[0], "choose_window was called with an empty histogram")
		self.assertEqual(chosen.call_count, 1)  # the receivable side only
		self.assertEqual(row.building_window_set, 1)  # ready: a reader answers zeros, never "calculating"
		self.assertEqual((row.building_lmin_payable, row.building_lmax_payable), rebuild.EMPTY_SIDE)
		self.assertEqual(rebuild.empty_sides(row, building=True), {"Payable"})
		self.assertEqual(rebuild.EMPTY_SIDE[0] > rebuild.EMPTY_SIDE[1], True)  # no real window looks like it
		self.assertEqual(
			(row.building_lmin_receivable, row.building_lmax_receivable),
			_expected_window(self.company, "Receivable"),
		)
		row = self.run_full()  # and the rest of the rebuild goes through
		self.assertEqual(row.rebuild_checkpoint["phase"], "replay")

	def test_k44_invoices_not_in_histogram_or_outliers(self):
		self.started()
		row = self.run_until("outliers")
		histogram = {int(lag): n for lag, n in row.rebuild_checkpoint["hist"]["Receivable"].items()}
		# other_company, null and empty write ledger rows: three terms of lag 900; the rest is not counted
		self.assertEqual(histogram.get(900), 3)
		self.assertEqual(histogram.get(10), 5)
		self.assertEqual(sum(histogram.values()), 8)
		row = self.run_until("invoices")
		included = {self.k48[key].name for key in ("other_company", "null", "empty")}
		self.assertEqual(
			{invoice for _, invoice, _ in _outliers(self.company, row.building_version)}, included
		)


class TwoThousandOutliersCase(RebuildBase):
	"""§4.4 at CI size: 2,000 outlier terms among 2,100 ordinary ones, written by bulk insert."""

	prefix_tag = "twok"

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		posting = fx.today
		stamp = frappe.utils.now_datetime()
		fields = [
			"name", "creation", "modified", "modified_by", "owner", "docstatus", "company",
			"posting_date", "due_date", "customer", "debit_to", "grand_total", "is_return",
		]  # fmt: skip
		rows = []
		for index in range(4100):
			late = index < 2000
			due = add_days(posting, 900 if late else 10)
			rows.append(
				(f"{cls.fx.prefix}-BULK-{index:05d}", stamp, stamp, "Administrator", "Administrator", 1,
				 cls.company, posting, due, fx.customer, fx.receivable, 100, 0)
			)  # fmt: skip
		frappe.db.bulk_insert(SI, fields, rows, chunk_size=1000)

	def test_2k_outliers(self):
		self.started()
		row = self.run_until("invoices")
		self.assertEqual(len(_outliers(self.company, row.building_version)), 2000)
		self.assertEqual(row.building_lmax_receivable, 10)  # the window follows the 2,100 ordinary terms


class _Clock:
	"""A clock the c2 unit reads: the test moves it, a spy on the set query adds the unit's duration."""

	now = 0.0

	def __call__(self) -> float:
		return self.now

	def step(self, seconds: float) -> float:
		"""Move the clock and return the new time."""
		self.now += seconds
		return self.now


def _bulk_names(prefix: str, side: str, key: str) -> str:
	return f"{prefix}-{side[0]}-{key}"


class OutlierParityCase(RebuildBase):
	"""The set-based phase 1b (c2) writes the rows the Python path writes (Design 10).

	The invoices are bulk rows (no ERPNext document) so that every header and schedule edge is exact. Each spec
	lists the term indexes that fall outside the window (10, 20) when the invoice writes ledger rows.
	"""

	prefix_tag = "c2par"
	WINDOW = (10, 20)
	SPECS = {
		"lag_09": {"schedule": [9], "expect": [1]},  # lmin - 1
		"lag_10": {"schedule": [10], "expect": []},  # lmin
		"lag_20": {"schedule": [20], "expect": []},  # lmax
		"lag_21": {"schedule": [21], "expect": [1]},  # lmax + 1
		"lag_neg": {"schedule": [-5], "expect": [1]},
		"far_late": {"schedule": [900], "expect": [1]},  # outside the window every real histogram picks
		"far_early": {"schedule": [-300], "expect": [1]},
		"two_term": {"schedule": [15, 25], "expect": [2]},
		"two_term_both": {"schedule": [5, 30], "expect": [1, 2]},
		"return": {"grand": -100, "is_return": 1, "due": 90, "schedule": [], "expect": [0]},  # term 0, lag 0
		"no_schedule_far": {"schedule": [], "due": 30, "expect": [0]},
		"no_schedule_in": {"schedule": [], "due": 15, "expect": []},
		"no_schedule_null_due": {"schedule": [], "due": None, "expect": [0]},  # due = posting, lag 0
		"null_schedule_due": {"schedule": [None], "due": 99, "expect": []},  # a row with no date: no term
		"null_schedule_due_two": {"schedule": [None, 40], "expect": [2]},
		"k44_zero": {"grand": 0, "schedule": [99], "expect": []},
		"rounded_total": {"grand": 0, "rounded": 100, "adjustment": "0.5", "schedule": [99], "expect": [1]},
		"rounded_zero_total": {
			"grand": 100,
			"rounded": 0,
			"adjustment": "0.4",
			"schedule": [99],
			"expect": [1],
		},
		"adjustment_no_rounded": {
			"grand": 0,
			"rounded": 0,
			"adjustment": "0.4",
			"schedule": [99],
			"expect": [],
		},
		"internal_same": {"internal": "same", "schedule": [99], "expect": []},
		"internal_other": {"internal": "other", "schedule": [99], "expect": [1]},
		"internal_null": {"internal": "null", "schedule": [99], "expect": [1]},
		"cancelled": {"docstatus": 2, "schedule": [99], "expect": []},
		"draft": {"docstatus": 0, "schedule": [99], "expect": []},
		"other_company": {"company": "other", "schedule": [99], "expect": []},
	}

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		stamp = frappe.utils.now_datetime()
		cls.posting = add_days(fx.today, -200)
		cls.other_company_name = f"{fx.prefix}-Elsewhere"
		cls.names = {"Receivable": [], "Payable": []}
		invoice_rows = {SI: [], PI: []}
		schedule_rows = []
		serial = 0
		for side, doctype in INVOICE_DOCTYPE.items():
			for key, spec in cls.SPECS.items():
				name = _bulk_names(fx.prefix, side, key)
				cls.names[side].append(name)
				internal = {"same": cls.company, "other": fx.prefix + "-Peer", "null": None}.get(
					spec.get("internal")
				)
				company = cls.other_company_name if spec.get("company") == "other" else cls.company
				due = spec.get("due", 15)
				party = (fx.customer, fx.receivable) if side == "Receivable" else (fx.supplier, fx.payable)
				flag = 1 if "internal" in spec else 0
				invoice_rows[doctype].append(
					(name, stamp, stamp, "Administrator", "Administrator", spec.get("docstatus", 1), company,
					 cls.posting, None if due is None else add_days(cls.posting, due), party[0], party[1],
					 spec.get("grand", 100), spec.get("rounded", 0), spec.get("adjustment", "0"),
					 spec.get("is_return", 0), flag, internal)
				)  # fmt: skip
				for idx, offset in enumerate(spec["schedule"], 1):
					serial += 1
					schedule_rows.append(
						(f"{fx.prefix}-PS-{serial}", stamp, stamp, "Administrator", "Administrator", 1, name,
						 "payment_schedule", doctype, idx, None if offset is None else add_days(cls.posting, offset))
					)  # fmt: skip
		for doctype, party_field, account_field, flag_field in (
			(SI, "customer", "debit_to", "is_internal_customer"),
			(PI, "supplier", "credit_to", "is_internal_supplier"),
		):
			fields = [
				"name", "creation", "modified", "modified_by", "owner", "docstatus", "company", "posting_date",
				"due_date", party_field, account_field, "grand_total", "rounded_total", "rounding_adjustment",
				"is_return", flag_field, "represents_company",
			]  # fmt: skip
			frappe.db.bulk_insert(doctype, fields, invoice_rows[doctype], chunk_size=1000)
		frappe.db.bulk_insert(
			"Payment Schedule",
			[
				"name",
				"creation",
				"modified",
				"modified_by",
				"owner",
				"docstatus",
				"parent",
				"parentfield",
				"parenttype",
				"idx",
				"due_date",
			],
			schedule_rows,
			chunk_size=1000,
		)

	@classmethod
	def tearDownClass(cls) -> None:
		frappe.db.rollback()
		for side, names in cls.names.items():
			frappe.db.delete("Payment Schedule", {"parent": ("in", names)})
			frappe.db.delete(INVOICE_DOCTYPE[side], {"name": ("in", names)})
		frappe.db.commit()
		super().tearDownClass()

	# --- helpers --------------------------------------------------------------------------------------

	def python_rows(self, side: str, window, version: int = 7) -> tuple:
		doctype = INVOICE_DOCTYPE[side]
		keys = [(doctype, name) for name in self.names[side]]
		return voucher_build.build(self.company, version, keys, {side: window}).outliers

	def set_rows(self, side: str, window, version: int = 7) -> list:
		doctype = INVOICE_DOCTYPE[side]
		upper = rebuild_reads.invoice_upper_bound(self.company, doctype, "", 10_000)
		return rebuild_reads.outlier_rows_range(self.company, version, side, window, "", upper)

	@staticmethod
	def columns(rows) -> set:
		return {
			(r["name"], r["side"], r["invoice"], r["term_idx"], r["due_date"], r["posting_date"])
			for r in rows
		}

	def expected(self, side: str) -> set:
		return {
			(side, _bulk_names(self.fx.prefix, side, key), idx)
			for key, spec in self.SPECS.items()
			for idx in spec["expect"]
		}

	def chosen_python_rows(self, row, side: str) -> set:
		window = (
			getattr(row, f"building_lmin_{side.lower()}"),
			getattr(row, f"building_lmax_{side.lower()}"),
		)
		rows = {
			(r["side"], r["invoice"], r["term_idx"])
			for r in self.python_rows(side, window, row.building_version)
		}
		self.assertTrue(
			rows, "the window of the fixture leaves no outlier: the comparison would prove nothing"
		)
		return rows

	def checkpoint(self) -> dict:
		return _state_row(self.company).rebuild_checkpoint

	def small_pages(self, start=2, top=2):
		for patcher in (
			patch.object(rebuild, "OUTLIER_PAGE_START", start),
			patch.object(rebuild, "OUTLIER_PAGE_INVOICES", top),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	# --- tests ----------------------------------------------------------------------------------------

	def test_set_outliers_equal_python_path(self):
		for side in INVOICE_DOCTYPE:
			for window in (self.WINDOW, (9, 21), (-5, 99), (0, 0)):
				with self.subTest(side=side, window=window):
					self.assertEqual(
						self.columns(self.set_rows(side, window)),
						self.columns(self.python_rows(side, window)),
					)
			with self.subTest(side=side, what="the cases of the fixture"):
				rows = self.set_rows(side, self.WINDOW)
				self.assertEqual(
					{(r["side"], r["invoice"], r["term_idx"]) for r in rows}, self.expected(side)
				)
				self.assertEqual(len(rows), len(self.columns(rows)))  # one row per term

	def test_set_outliers_range_resume(self):
		"""A range is the invoices after the cursor: ranges in a row cover the side once; a retried unit is clean."""
		self.small_pages()
		for side, doctype in INVOICE_DOCTYPE.items():
			after, seen = "", []
			while (upper := rebuild_reads.invoice_upper_bound(self.company, doctype, after, 5)) is not None:
				seen += rebuild_reads.outlier_rows_range(self.company, 7, side, self.WINDOW, after, upper)
				after = upper
			self.assertEqual(self.columns(seen), self.columns(self.python_rows(side, self.WINDOW)))
			self.assertEqual(len(seen), len(self.columns(seen)))  # no term twice
		self.started()
		self.run_until("outliers")
		deadlock = [
			frappe.QueryDeadlockError()
		]  # the first write of a unit loses a deadlock: the unit runs again
		real = writer.apply
		written = []

		def apply(lock, company, build_version, result):
			written.append(result.outlier_keys)
			if deadlock:
				raise deadlock.pop()
			return real(lock, company, build_version, result)

		with patch.object(writer, "apply", apply):
			for _ in range(60):
				self.assertEqual(self.slice_once(), rebuild.CONTINUE)
				if not deadlock:
					break
			else:
				self.fail("no unit wrote an outlier row")
		self.assertEqual(
			written[0], written[1]
		)  # the retry read the same range again, from the committed cursor
		self.assertNotIn("error", self.checkpoint()["c2"])  # a deadlock is no c2 error: the unit is retried
		row = self.run_until("invoices")
		version = row.building_version
		self.assertEqual(
			_outliers(self.company, version),
			self.chosen_python_rows(row, "Receivable") | self.chosen_python_rows(row, "Payable"),
		)

	def test_window_columns_set_in_last_unit(self):
		self.small_pages()
		self.started()
		self.run_until("outliers")
		units = 0
		while self.phase() == "outliers":
			self.assertLess(units, 60, "phase 1b does not end")
			row = _state_row(self.company)
			self.assertEqual(row.building_window_set, 0)  # A3: the window shows with its last outlier row
			self.assertEqual((row.building_lmin_receivable, row.building_lmax_receivable), (0, 0))
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
			units += 1
		self.assertGreater(units, 4)  # many small units, one window flip
		row = _state_row(self.company)
		self.assertEqual(row.rebuild_checkpoint["phase"], "invoices")
		self.assertEqual(row.building_window_set, 1)
		self.assertGreater(row.rebuild_checkpoint["c2"]["units"], 2)  # the set path ran
		self.assertEqual(
			_outliers(self.company, row.building_version),
			self.chosen_python_rows(row, "Receivable") | self.chosen_python_rows(row, "Payable"),
		)

	def test_c2_off_by_key_mid_phase_uses_old_path(self):
		self.small_pages()
		self.started()
		self.run_until("outliers")
		modes = iter(["shadow", "shadow", "off"])
		with (
			patch.object(switches, "open_selector_mode", side_effect=lambda: next(modes, "shadow")),
			patch.object(
				rebuild_reads, "outlier_terms_range", wraps=rebuild_reads.outlier_terms_range
			) as sets,
			patch.object(rebuild_reads, "outlier_rows", wraps=rebuild_reads.outlier_rows) as old,
		):
			row = self.run_until("invoices")
		self.assertEqual(sets.call_count, 2)  # two set units, then the key went `off`
		self.assertGreater(old.call_count, 0)  # the old path read the rest from the same cursor
		self.assertEqual(
			row.rebuild_checkpoint["select"]["effective"], "off"
		)  # sticky: `shadow` again did not bring c2 back
		self.assertEqual(
			_outliers(self.company, row.building_version),
			self.chosen_python_rows(row, "Receivable") | self.chosen_python_rows(row, "Payable"),
		)

	def test_c2_not_run_when_the_key_is_off_from_the_start(self):
		self.small_pages()
		with (
			patch.object(switches, "open_selector_mode", return_value="off"),
			patch.object(rebuild_reads, "outlier_terms_range") as sets,
			patch.object(rebuild_reads, "invoice_upper_bound") as bound,
		):
			self.started()
			row = self.run_until("invoices")
		sets.assert_not_called()
		bound.assert_not_called()
		self.assertNotIn("c2", row.rebuild_checkpoint)  # the mode was frozen `off` at the start: no c2 state
		self.assertEqual(
			_outliers(self.company, row.building_version),
			self.chosen_python_rows(row, "Receivable") | self.chosen_python_rows(row, "Payable"),
		)

	def test_c2_error_falls_back_for_the_range(self):
		self.small_pages()
		self.started()
		self.run_until("outliers")
		real = rebuild_reads.outlier_terms_range
		calls = []

		def broken(*args, **kwargs):
			calls.append(args)
			if len(calls) == 2:
				frappe.db.sql(f"DELETE FROM `{OUTLIER_TABLE}` WHERE company = %s", (self.company,))  # undone
				raise ValueError(f"{self.names['Receivable'][0]} cannot be read")
			return real(*args, **kwargs)

		with (
			patch.object(rebuild_reads, "outlier_terms_range", broken),
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
			patch.object(frappe, "logger") as logger,
		):
			row = self.run_until("invoices")
		self.assertEqual(len(calls), 2)  # c2 is off for the range and the rest of the phase
		c2 = row.rebuild_checkpoint["c2"]
		self.assertEqual(c2["error"], "ValueError")
		self.assertEqual(c2["units"], 1)
		kinds = [call.args[0] for call in alert.call_args_list]
		self.assertEqual(kinds.count("open_selector_failed"), 1)
		logged = " ".join(str(call) for call in logger.mock_calls)
		self.assertIn("ValueError", logged)
		self.assertNotIn(self.names["Receivable"][0], logged)  # the class only, never the message
		self.assertEqual(
			_outliers(self.company, row.building_version),
			self.chosen_python_rows(row, "Receivable") | self.chosen_python_rows(row, "Payable"),
		)

	def test_c2_first_unit_is_small_then_time_sized(self):
		"""n starts at the start page, grows at most 2x per unit to the clamp, and follows a slow unit (C2-SWP-1)."""
		self.small_pages(start=4, top=12)
		clock = _Clock()
		real = rebuild_reads.outlier_terms_range
		durations = [0.001, 0.001, 30.0]  # seconds of the first three set units

		def spy(*args, **kwargs):
			clock.now += durations.pop(0) if durations else 0.001
			return real(*args, **kwargs)

		self.started()
		self.run_until("outliers")
		with (
			patch.object(rebuild, "_clock", clock),
			patch.object(rebuild, "C2_UNIT_TARGET_MS", 15_000),  # the numbers below are for a 15 s target
			patch.object(rebuild_reads, "outlier_terms_range", spy),
			patch.object(
				rebuild_reads, "invoice_upper_bound", wraps=rebuild_reads.invoice_upper_bound
			) as bound,
		):
			row = self.run_until("invoices")
		sizes = [call.args[3] for call in bound.call_args_list]
		self.assertEqual(
			sizes[:5], [4, 8, 12, 6, 6]
		)  # x2, x2 to the clamp; 30 s for 12 invoices -> 6; a side ends
		self.assertEqual(row.rebuild_checkpoint["c2"]["unit_max_ms"], 30_000)
		self.assertTrue(set(sizes) <= set(range(4, 13)))

	def test_c2_skip_start_ends_slice(self):
		"""A later unit whose predicted time does not fit the slice timeout does not start; the first always runs."""
		self.small_pages()
		clock = _Clock()
		real = rebuild_reads.outlier_terms_range

		def slow(*args, **kwargs):
			clock.now += 190.0  # a 2-invoice unit of 190 s: the next one is predicted at 190 s as well
			return real(*args, **kwargs)

		row = self.started()
		self.run_until("outliers")
		with (
			patch.object(rebuild, "_clock", clock),
			patch.object(rebuild_reads, "outlier_terms_range", wraps=slow) as sets,
			patch.object(rebuild, "REBUILD_SLICE_S", 1000),  # the budget is not the reason the slice ends
		):
			outcome = rebuild.run_rebuild_slice(self.company, row.building_version)
		self.assertEqual(outcome, rebuild.CONTINUE)
		self.assertEqual(sets.call_count, 1)  # the first unit ran; the second would not fit in 300 s: skipped
		checkpoint = self.checkpoint()
		self.assertEqual(checkpoint["c2"]["units"], 1)
		self.assertEqual(  # one unit of 2 invoices moved the cursor; the skipped unit moved nothing
			checkpoint["cursor"]["after"], rebuild_reads.invoice_upper_bound(self.company, SI, "", 2)
		)
		with patch.object(rebuild, "_clock", clock):
			self.slice_once()  # the next slice runs its first unit, whatever the prediction says
		self.assertEqual(self.checkpoint()["c2"]["units"], 2)

	def test_c2_dead_resume_uses_old_path(self):
		"""A dead chain in a c2 unit costs one attributed resume, then the old path runs from the same cursor (C2-RES-2)."""
		self.small_pages()
		self.started()
		self.run_until("outliers")
		for _ in range(2):
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		before = self.checkpoint()
		self.assertEqual(before["phase"], "outliers")
		_sql_set(
			self.company, building_heartbeat=now_datetime() - timedelta(seconds=2 * REBUILD_SLICE_S + 60)
		)
		self.assertTrue(rebuild.resume_if_dead(self.company))
		resumed = self.checkpoint()
		self.assertEqual(resumed["c2"]["dead_resumes"], 1)
		self.assertEqual(resumed.get("resumes", 0), before.get("resumes", 0))  # not toward RESUME_CAP
		with (
			patch.object(rebuild_reads, "outlier_terms_range") as sets,
			patch.object(rebuild_reads, "invoice_page", wraps=rebuild_reads.invoice_page) as pages,
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
		):
			row = self.run_until("invoices")
		sets.assert_not_called()
		self.assertEqual(pages.call_args_list[0].args[2], before["cursor"]["after"])  # the same `after`
		self.assertEqual(row.rebuild_checkpoint["c2"]["error"], "DeadResume")
		self.assertEqual([c.args[0] for c in alert.call_args_list].count("open_selector_failed"), 0)
		self.assertIsNone(row.error_code)
		self.assertNotEqual(row.last_rebuild_outcome, rebuild.FAILED)
		self.assertEqual(
			_outliers(self.company, row.building_version),
			self.chosen_python_rows(row, "Receivable") | self.chosen_python_rows(row, "Payable"),
		)
		self.run_to_flip()
		summary = _summary(self.company, row.building_version)
		self.assertEqual(summary["verdict"], "no_evidence")  # a dead c2 unit is no failure of c2
		self.assertEqual(summary["counters"]["c2_error"], "DeadResume")

	def test_c2_second_death_counts_toward_resume_cap(self):
		"""The old-path unit after a c2 death dies too: that death is a normal resume, so RESUME_CAP can trip."""
		self.small_pages()
		self.started()
		self.run_until("outliers")
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		for death in (1, 2):
			_sql_set(
				self.company, building_heartbeat=now_datetime() - timedelta(seconds=2 * REBUILD_SLICE_S + 60)
			)
			self.assertTrue(rebuild.resume_if_dead(self.company))  # no unit committed in between
			checkpoint = self.checkpoint()
			self.assertEqual(checkpoint["c2"]["dead_resumes"], 1)
			self.assertEqual(checkpoint.get("resumes", 0), death - 1)


class OutlierParityBulkCase(RebuildBase):
	"""§4.4 at CI size through c2: 2,000 outlier terms among 2,100 ordinary ones, in 2,000-invoice units."""

	prefix_tag = "c2twok"

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		posting = fx.today
		stamp = frappe.utils.now_datetime()
		fields = [
			"name", "creation", "modified", "modified_by", "owner", "docstatus", "company",
			"posting_date", "due_date", "customer", "debit_to", "grand_total", "is_return",
		]  # fmt: skip
		rows = []
		for index in range(4100):
			late = index < 2000
			due = add_days(posting, 900 if late else 10)
			rows.append(
				(f"{cls.fx.prefix}-BULK-{index:05d}", stamp, stamp, "Administrator", "Administrator", 1,
				 cls.company, posting, due, fx.customer, fx.receivable, 100, 0)
			)  # fmt: skip
		frappe.db.bulk_insert(SI, fields, rows, chunk_size=1000)

	def test_two_thousand_outliers(self):
		self.started()
		with patch.object(
			rebuild_reads, "invoice_upper_bound", wraps=rebuild_reads.invoice_upper_bound
		) as bound:
			row = self.run_until("invoices")
		self.assertEqual(bound.call_args_list[0].args[3], 2000)  # the first unit is the start page
		self.assertEqual(len(_outliers(self.company, row.building_version)), 2000)
		self.assertEqual(row.building_lmax_receivable, 10)
		self.assertGreater(row.rebuild_checkpoint["c2"]["units"], 1)


class SiteSlotCase(RebuildBase):
	prefix_tag = "slot"

	def setUp(self):
		super().setUp()
		prefix = f"jarvis:pcal2:test:bench_build:{uuid4().hex}:"
		self.enterContext(patch.object(bench_slots, "_SLOT_PREFIX", prefix))
		self.enterContext(patch.object(bench_slots.constants, "BENCH_BUILD_SLOTS", 1))
		self.bench_key = f"{prefix}0"
		self.addCleanup(frappe.cache.execute_command, "DEL", self.bench_key)

	@classmethod
	def build_data(cls) -> None:
		cls.fx.invoice(terms=0)

	def large_start(self, company=None):
		"""A state that is large enough to need the site slot, then a rebuild for a new format."""
		company = company or self.company
		state.create(company)
		_sql_set(company, index_rows=LARGE_REBUILD_ROWS, build_version=5, index_format="pcal-index-0")
		version = rebuild.start_rebuild(company, "format")
		self.assertTrue(version)
		return version

	def holder(self, age: timedelta = timedelta(0)) -> str:
		company = self.other_company()
		_sql_set(company, building_version=11, building_large=1, building_heartbeat=now_datetime() - age)
		return company

	def test_parked_slice_does_not_requeue(self):
		holder = self.holder()
		self.large_start()
		self.assertEqual(self.phase(), "slot")
		self.enqueue.reset_mock()
		with patch.object(rebuild.time, "sleep") as sleep:
			self.assertEqual(self.slice_once(), rebuild.WAITING)
		sleep.assert_not_called()
		row = _state_row(self.company)
		self.assertEqual(row.rebuild_checkpoint["phase"], "slot")
		self.assertEqual(row.building_large, 0)
		self.assertEqual(_state_row(holder).building_large, 1)
		self.assertIn("parked_at", row.rebuild_checkpoint)
		self.enqueue.assert_not_called()
		self.assertEqual(_count(ITEM_TABLE, self.company), 0)

	def test_site_slot_held_while_holder_continuation_queued(self):
		holder = self.holder(age=timedelta(minutes=10))
		_sql_set(holder, rebuild_checkpoint=json.dumps({"slice_seq": 1}))
		self.large_start()
		holder_id = rebuild.pending_job_id(_state_row(holder))
		with patch.object(
			jobs, "chain_job_status", side_effect=lambda id_: "queued" if id_ == holder_id else None
		):
			self.assertEqual(self.slice_once(), rebuild.WAITING)

	def test_resume_parked_checks_site_and_bench_slot(self):
		holder = self.holder()
		self.large_start()
		self.assertEqual(self.slice_once(), rebuild.WAITING)
		self.enqueue.reset_mock()
		row = _state_row(self.company)
		with patch.object(rebuild, "_bench_slot_available", return_value=False) as bench:
			self.assertFalse(rebuild.resume_parked(self.company, row))
			bench.assert_not_called()
			_sql_set(holder, building_large=0)
			self.assertFalse(rebuild.resume_parked(self.company, row))
			bench.assert_called_once()
		self.enqueue.assert_not_called()
		self.assertTrue(rebuild.resume_parked(self.company, row))
		self.enqueue.assert_called_once()

	def test_resume_parked_counts_no_resume(self):
		holder = self.holder()
		self.large_start()
		self.assertEqual(self.slice_once(), rebuild.WAITING)
		_sql_set(holder, building_large=0)
		row = _state_row(self.company)
		self.enqueue.reset_mock()
		self.assertFalse(rebuild.resume_if_dead(self.company, row))
		self.assertTrue(rebuild.resume_parked(self.company, row))
		self.assertEqual(self.enqueue.call_args.kwargs["job_id"], rebuild.pending_job_id(row))
		self.assertEqual(_state_row(self.company).rebuild_checkpoint.get("resumes", 0), 0)
		with patch.object(jobs, "chain_job_status", return_value="queued"):
			self.assertFalse(rebuild.resume_parked(self.company, row))
		self.enqueue.assert_called_once()
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertNotIn("parked_at", _state_row(self.company).rebuild_checkpoint)

	def test_large_rebuild_claims_the_slot_when_free(self):
		self.large_start()
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		row = _state_row(self.company)
		self.assertEqual(row.building_large, 1)
		self.assertEqual(row.rebuild_checkpoint["phase"], "hist")

	def test_holder_with_old_heartbeat_does_not_block(self):
		holder = self.holder(age=timedelta(seconds=2 * REBUILD_SLICE_S + 60))
		self.large_start()
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertEqual(_state_row(self.company).building_large, 1)
		self.assertEqual(_state_row(holder).building_large, 1)  # not our row: never touched

	def test_small_rebuild_does_not_wait(self):
		holder = self.holder()
		self.started()  # first fill: index_rows = 0, a small rebuild
		self.assertEqual(self.phase(), "hist")
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		row = _state_row(self.company)
		self.assertEqual(row.building_large, 0)  # it never takes the slot
		self.assertEqual(_state_row(holder).building_large, 1)

	def test_small_rebuild_takes_no_slot(self):
		self.assertTrue(bench_slots.claim("other-bench-holder", "duck"))
		self.started()
		with patch.object(bench_slots, "claim", wraps=bench_slots.claim) as claim:
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		claim.assert_not_called()
		self.assertEqual(_state_row(self.company).building_large, 0)

	def test_slot_renewed_on_heartbeat(self):
		self.large_start()
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		frappe.cache.execute_command("EXPIRE", self.bench_key, 10)
		beat = _state_row(self.company).building_heartbeat
		with patch.object(rebuild, "now_datetime", return_value=beat + timedelta(seconds=60)):
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertEqual(_state_row(self.company).building_heartbeat, beat + timedelta(seconds=60))
		self.assertGreater(frappe.cache.execute_command("TTL", self.bench_key), 10)

		# pcal_tick calls resume_if_dead even if the continuation is still queued.
		frappe.cache.execute_command("EXPIRE", self.bench_key, 10)
		_sql_set(self.company, building_heartbeat=now_datetime() - timedelta(minutes=10))
		with patch.object(jobs, "chain_job_status", return_value="queued"):
			self.assertFalse(rebuild.resume_if_dead(self.company, _state_row(self.company)))
		self.assertGreater(frappe.cache.execute_command("TTL", self.bench_key), 10)
		row = self.run_full()
		self.assertEqual(rebuild.run_rebuild_slice(self.company, row.building_version), rebuild.FLIPPED)
		self.assertEqual(frappe.cache.execute_command("EXISTS", self.bench_key), 0)

	def test_large_replay_heartbeat_busy_requeues_rq_slice(self):
		version = self.large_start()
		row = self.run_full()
		seq = row.rebuild_checkpoint["slice_seq"]
		running_id = rebuild.pending_job_id(row)
		self.addCleanup(
			frappe.cache.execute_command, "DEL", index_keys.key(self.company, "rebuild_busy", version, seq)
		)
		self.enqueue.reset_mock()
		with (
			patch.object(jobs, "get_current_job", return_value=MagicMock(id=jobs.create_job_id(running_id))),
			patch.object(rebuild_flip._Replay, "_touch_heartbeat", side_effect=lock_mod.WriterBusy),
			patch.object(rebuild_flip._Replay, "_replay_run") as replay,
		):
			self.assertEqual(rebuild.run_rebuild_slice(self.company, version, slice_seq=seq), rebuild.BUSY)
		# The first heartbeat comes before replay. A busy heartbeat leaves the checkpoint unchanged.
		replay.assert_not_called()
		self.enqueue.assert_called_once()
		queued = self.enqueue.call_args.kwargs
		self.assertNotEqual(queued["job_id"], running_id)
		self.assertTrue(queued["job_id"].startswith(f"{jobs.rebuild_job_id(self.company, version, seq)}:b"))
		self.assertEqual(queued["slice_seq"], seq)
		current = _state_row(self.company)
		self.assertEqual(current.rebuild_checkpoint, row.rebuild_checkpoint)
		self.assertEqual(rebuild.pending_job_id(current), queued["job_id"])

	def test_slot_renewed_when_continuation_is_enqueued(self):
		self.large_start()
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)

		def enqueue(*args, **kwargs):
			frappe.cache.execute_command("EXPIRE", self.bench_key, 10)
			return "job"

		self.enqueue.side_effect = enqueue
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertGreater(frappe.cache.execute_command("TTL", self.bench_key), 10)

	def test_failed_large_slice_releases_slots_and_claims_again(self):
		self.large_start()
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertFalse(bench_slots.available())
		with patch.object(rebuild._Slice, "_hist", side_effect=RuntimeError("test failure")):
			self.assertEqual(self.slice_once(), rebuild.FAILED)
		failed = _state_row(self.company)
		self.assertEqual(failed.last_rebuild_outcome, rebuild.FAILED)
		self.assertEqual(failed.building_large, 0)
		self.assertTrue(bench_slots.available())
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertEqual(_state_row(self.company).building_large, 1)
		self.assertFalse(bench_slots.available())

	def test_failed_renewal_parks_index_build(self):
		self.large_start()
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		before = _state_row(self.company)
		bench_slots.release(self.company, "index")
		self.assertTrue(bench_slots.claim("other-bench-holder", "duck"))
		self.enqueue.reset_mock()
		self.assertEqual(self.slice_once(), rebuild.WAITING)
		parked = _state_row(self.company)
		self.assertTrue(rebuild.is_parked(parked))
		self.assertEqual(parked.building_large, 0)
		for field in ("phase", "cursor", "done"):
			self.assertEqual(parked.rebuild_checkpoint[field], before.rebuild_checkpoint[field])
		self.assertFalse(rebuild.resume_parked(self.company, parked))
		self.enqueue.assert_not_called()
		bench_slots.release("other-bench-holder", "duck")
		self.assertTrue(rebuild.resume_parked(self.company, parked))
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertFalse(rebuild.is_parked(_state_row(self.company)))

	def test_site_slot_under_site_lock(self):
		"""The check and the claim run under `site_lock`: while another process holds it, nobody claims."""
		self.large_start()

		def claim_in_other_process():
			outcome = rebuild.run_rebuild_slice(self.company, _state_row(self.company).building_version)
			return {"outcome": outcome}

		with patch.object(rebuild, "REBUILD_SLICE_S", 0), site_lock(rebuild.SLOT_LOCK):
			result, _ = run_isolated(claim_in_other_process, reopen=True)
		self.assertEqual(result["outcome"], rebuild.WAITING)
		self.assertEqual(_state_row(self.company).building_large, 0)
		# the lock free again: the same slice claims
		with patch.object(rebuild, "REBUILD_SLICE_S", 0):
			result, _ = run_isolated(claim_in_other_process, reopen=True)
		self.assertEqual(result["outcome"], rebuild.CONTINUE)
		self.assertEqual(_state_row(self.company).building_large, 1)

	def test_second_large_rebuild_waits_for_the_first_across_processes(self):
		first, second = self.company, self.other_company()
		self.large_start(first)
		self.large_start(second)

		def claim(company):
			def work():
				with patch.object(rebuild, "REBUILD_SLICE_S", 0):
					outcome = rebuild.run_rebuild_slice(company, _state_row(company).building_version)
				return {"outcome": outcome}

			return work

		won, _ = run_isolated(claim(first), reopen=True)
		lost, _ = run_isolated(claim(second), reopen=True)
		self.assertEqual((won["outcome"], lost["outcome"]), (rebuild.CONTINUE, rebuild.WAITING))
		self.assertEqual((_state_row(first).building_large, _state_row(second).building_large), (1, 0))


class MaintenanceCase(RebuildBase):
	"""Maintenance mode ends a slice after the unit in hand and queues nothing; the chain resumes for free."""

	prefix_tag = "mnt"

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		si1 = fx.invoice(amount=100, terms=2)
		fx.payment_entry(si1, amount=25, term=f"{fx.prefix}-Term-1")
		fx.invoice(terms=0, posting_date=add_days(fx.today, -30))
		fx.invoice(terms=0, due_date=add_days(fx.today, 600))  # an outlier
		fx.invoice(side="Payable", terms=2)
		fx.advance()
		fx.journal_entry()

	def setUp(self) -> None:
		super().setUp()
		self.addCleanup(switches.consume_chain_stopped, self.company, "index")
		switches.consume_chain_stopped(self.company, "index")

	def maintenance(self, *answers):
		"""`switches.maintenance_on` patched: True, or the given sequence of answers."""
		if answers:
			return patch.object(switches, "maintenance_on", side_effect=list(answers))
		return patch.object(switches, "maintenance_on", return_value=True)

	def seq(self) -> int:
		return rebuild._slice_seq(_state_row(self.company))

	def run_slice(self, version: int, **kwargs) -> str:
		"""A slice by the function, not the job entry: the entry is gated and maintenance is the gate."""
		return rebuild.run_rebuild_slice(self.company, version, slice_seq=self.seq(), **kwargs)

	def stopped_slice(self, version: int) -> str:
		with self.maintenance():
			return self.run_slice(version)

	def resume(self, version: int, status) -> bool:
		"""What the next scheduler tick does: the heartbeat is old and the pending job is `status`."""
		_sql_set(
			self.company, building_heartbeat=now_datetime() - timedelta(seconds=2 * REBUILD_SLICE_S + 60)
		)
		with patch.object(jobs, "chain_job_status", return_value=status):
			return rebuild.resume_if_dead(self.company)

	def resumes(self) -> int:
		return (_state_row(self.company).rebuild_checkpoint or {}).get("resumes", 0)

	def test_maintenance_stops_slice_after_one_unit(self):
		version = self.started().building_version
		before = _state_row(self.company)
		self.enqueue.reset_mock()
		with patch.object(rebuild.metrics, "metrics_line", wraps=rebuild.metrics.metrics_line) as line:
			outcome = self.stopped_slice(version)
		self.assertEqual(outcome, rebuild.STOPPED)
		fields = next(call.kwargs for call in line.call_args_list if call.args[0] == "rebuild")
		self.assertEqual(
			(fields["outcome"], fields["units"], fields["reason"]), ("stopped", 1, "maintenance")
		)
		row = _state_row(self.company)
		self.assertEqual(rebuild._slice_seq(row), rebuild._slice_seq(before))
		self.assertNotEqual(row.rebuild_checkpoint, before.rebuild_checkpoint)  # the unit committed
		self.assertEqual((row.building_version, row.build_version), (version, 0))
		self.enqueue.assert_not_called()
		self.assertTrue(switches.chain_stopped(self.company, "index"))

	def test_maintenance_off_does_not_mark_or_stop(self):
		version = self.started().building_version
		self.assertEqual(self.run_slice(version), rebuild.REPLAY)
		self.assertFalse(switches.chain_stopped(self.company, "index"))

	def test_resume_after_maintenance_is_free(self):
		version = self.started().building_version
		for status in ("finished", None):
			with self.subTest(pending_status=status):
				self.assertEqual(self.stopped_slice(version), rebuild.STOPPED)
				seq, resumes = self.seq(), self.resumes()
				frappe.clear_cache()  # `bench migrate` does it; the marker must survive
				self.assertTrue(switches.chain_stopped(self.company, "index"))
				self.enqueue.reset_mock()
				self.assertTrue(self.resume(version, status))
				self.assertEqual(self.enqueue.call_args.kwargs["build_version"], version)
				self.assertEqual(self.enqueue.call_args.kwargs["slice_seq"], seq)
				self.assertEqual((self.seq(), self.resumes()), (seq, resumes))
				self.assertEqual(_state_row(self.company).building_version, version)
				self.assertFalse(switches.chain_stopped(self.company, "index"))

	def test_four_maintenance_cycles_no_resume_cap(self):
		version = self.started().building_version
		for cycle in range(rebuild.RESUME_CAP + 1):
			with self.subTest(cycle=cycle):
				self.assertEqual(self.stopped_slice(version), rebuild.STOPPED)
				frappe.clear_cache()
				self.assertTrue(self.resume(version, "finished"))
		row = _state_row(self.company)
		self.assertEqual(self.resumes(), 0)
		self.assertIsNone(row.error_code)
		self.assertEqual(self.run_full().rebuild_checkpoint["phase"], "replay")  # the build still runs

	def test_deadline_spent_and_maintenance_stops_without_seq_advance(self):
		"""The maintenance check comes before the deadline test: the deadline would have answered CONTINUE."""
		version = self.started().building_version
		seq = self.seq()
		self.enqueue.reset_mock()
		with patch.object(rebuild, "REBUILD_SLICE_S", 0):
			self.assertEqual(self.stopped_slice(version), rebuild.STOPPED)
		self.assertEqual(self.seq(), seq)
		self.enqueue.assert_not_called()
		self.assertTrue(switches.chain_stopped(self.company, "index"))

	def test_unit_that_sets_replay_and_maintenance_stops(self):
		"""The unit that sets phase `replay` would answer REPLAY and queue the replay slice; it stops instead."""
		version = self.started().building_version
		unit_sets_replay = []
		real = rebuild._Slice._commit_unit

		def commit_unit(slice_, lock, row, checkpoint, fields, **kwargs):
			unit_sets_replay[:] = [checkpoint["phase"] == "replay"]
			return real(slice_, lock, row, checkpoint, fields, **kwargs)

		with (
			patch.object(rebuild._Slice, "_commit_unit", commit_unit),
			patch.object(rebuild, "REBUILD_SLICE_S", 0),
			patch.object(switches, "maintenance_on", side_effect=lambda: unit_sets_replay == [True]),
		):
			for _ in range(400):
				seq = self.seq()
				self.enqueue.reset_mock()
				outcome = self.run_slice(version)
				if outcome == rebuild.STOPPED:
					break
				self.assertEqual(outcome, rebuild.CONTINUE)
			else:
				self.fail("no unit set the replay phase")
		row = _state_row(self.company)
		self.assertEqual(row.rebuild_checkpoint["phase"], "replay")  # the unit committed
		self.assertEqual(rebuild._slice_seq(row), seq)
		self.enqueue.assert_not_called()
		self.assertTrue(switches.chain_stopped(self.company, "index"))

	def test_replay_funnel_clears_next_seq(self):
		"""Maintenance turned on after the `_commit_unit` check: `run` still stops and queues no next slice."""
		version = self.started().building_version
		self.enqueue.reset_mock()
		with patch.object(rebuild, "REBUILD_SLICE_S", 0), self.maintenance(False, True):
			outcome = self.run_slice(version)
		self.assertEqual(outcome, rebuild.STOPPED)
		self.enqueue.assert_not_called()
		self.assertTrue(switches.chain_stopped(self.company, "index"))

	def test_maintenance_during_busy_retry_stops_without_enqueue(self):
		"""WriterBusy with maintenance on: the busy-retry path must not queue another slice."""
		version = self.started().building_version
		self.enqueue.reset_mock()
		with lock_mod.writer_lock(self.company), self.maintenance():
			outcome = self.run_slice(version)
		self.assertEqual(outcome, rebuild.STOPPED)
		self.enqueue.assert_not_called()
		self.assertTrue(switches.chain_stopped(self.company, "index"))

	def test_maintenance_in_replay_does_not_flip(self):
		for where in ("delta run", "final step"):
			with self.subTest(stop_in=where):
				_wipe(self.company)
				version = self.started().building_version
				self.run_full()
				before = _state_row(self.company)
				self.enqueue.reset_mock()
				if where == "delta run":
					cuts = patch.object(delta, "PAGE_LIMIT", 1)  # work is left when maintenance is seen
				else:
					cuts = patch.object(rebuild_flip, "REBUILD_SLICE_S", 0)  # the time check of the catch-up
				with cuts, self.maintenance():
					outcome = rebuild.run_rebuild_slice(self.company, version)
				self.assertEqual(outcome, rebuild.STOPPED)
				self.assertNotEqual(outcome, rebuild.FLIPPED)
				row = _state_row(self.company)
				self.assertEqual((row.building_version, row.build_version), (version, 0))
				self.assertEqual(rebuild._slice_seq(row), rebuild._slice_seq(before))
				self.enqueue.assert_not_called()
				self.assertTrue(switches.chain_stopped(self.company, "index"))
				switches.consume_chain_stopped(self.company, "index")


class _Crash(BaseException):
	"""A worker that dies: nothing catches it."""


class SelectorStepCase(RebuildBase):
	"""The selector step at the head of phase 2, the mode frozen at the start (Design 1, 6, 7).

	The fixture ledger is small, so the company path reads it in one unit; `walk()` makes the walk path read it in
	many small units.
	"""

	prefix_tag = "selstep"

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		si1 = fx.invoice(amount=100, terms=2)
		fx.payment_entry(si1, amount=25, term=f"{fx.prefix}-Term-1")
		si2 = fx.invoice(terms=0, posting_date=add_days(fx.today, -30))
		fx.credit_note(si2, amount=20)
		fx.invoice(terms=0, due_date=add_days(fx.today, 600))
		fx.invoice(side="Payable", terms=2)
		fx.advance()
		fx.journal_entry()
		fx.payment_entry(side="Receivable", amount=40)

	def setUp(self) -> None:
		super().setUp()
		self.addCleanup(switches.consume_chain_stopped, self.company, "index")
		switches.consume_chain_stopped(self.company, "index")

	# --- helpers --------------------------------------------------------------------------------------

	@staticmethod
	def mode(value):
		return patch.object(switches, "open_selector_mode", return_value=value)

	def walk(self, limit=4, scan=40, page_max=50) -> None:
		"""The walk path, in tiny pages: the company path is off, and the page and scan sizes are small."""
		for target, name, value in (
			(open_selector, "SELECT_COMPANY_READ_MAX", 3),
			(open_selector, "SELECT_PAGE_ROWS", limit),
			(open_selector, "SELECT_SCAN_ROWS", scan),
			(rebuild, "SELECT_PAGE_MIN", 1),
			(rebuild, "SELECT_PAGE_MAX", page_max),
			(rebuild, "SELECT_SCAN_MIN", 1),
			(rebuild, "SELECT_SCAN_MAX", 1000),
		):
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)

	def checkpoint(self) -> dict:
		return _state_row(self.company).rebuild_checkpoint

	def select(self) -> dict:
		return self.checkpoint()["select"]

	def edit(self, mutate) -> None:
		checkpoint = json.loads(json.dumps(self.checkpoint()))
		mutate(checkpoint)
		_sql_set(self.company, rebuild_checkpoint=json.dumps(checkpoint))

	def candidates(self, version: int) -> set:
		frappe.db.rollback()
		return set(
			frappe.db.sql(
				f"SELECT voucher_type, voucher_no, reason FROM `{CANDIDATE_TABLE}` "
				"WHERE company = %s AND build_version = %s",
				(self.company, version),
			)
		)

	def off_signature(self) -> list:
		"""The rows of a build with the selector off; the company is wiped again."""
		with self.mode("off"):
			version = self.started().building_version
			self.run_full()
		signature = _signature(self.company, version)
		_wipe(self.company)
		return signature

	def select_one_unit(self) -> None:
		"""Run exactly one select unit of a started build (the walk path leaves the selector unfinished)."""
		self.run_until("invoices")
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)

	def kill_chain(self) -> None:
		_sql_set(
			self.company, building_heartbeat=now_datetime() - timedelta(seconds=2 * REBUILD_SLICE_S + 60)
		)

	def seq(self) -> int:
		return rebuild._slice_seq(_state_row(self.company))

	def maintenance_slice(self, version: int) -> str:
		with patch.object(switches, "maintenance_on", return_value=True):
			return rebuild.run_rebuild_slice(self.company, version, slice_seq=self.seq())

	def timed_select(self, clock, seconds, rows=None, examined=None):
		"""`select_unit` as it is, but each call takes the next duration on the unit clock and reports given sizes."""
		real = open_selector.select_unit
		plan = iter(
			zip(seconds, rows or [None] * len(seconds), examined or [None] * len(seconds), strict=True)
		)

		def spy(company, cursor):
			unit = real(company, cursor)
			step, unit_rows, unit_examined = next(plan, (0.001, None, None))
			clock.now += step
			return replace(
				unit,
				rows=unit.rows if unit_rows is None else unit_rows,
				examined=unit.examined if unit_examined is None else unit_examined,
			)

		return patch.object(open_selector, "select_unit", spy)

	# --- the mode, frozen at the start ----------------------------------------------------------------

	def test_mode_frozen_at_start(self):
		with self.mode("shadow"):
			version = self.started().building_version
		with self.mode(None):  # the key cannot be read mid-build: the frozen mode stays
			row = self.run_full()
		select = row.rebuild_checkpoint["select"]
		self.assertEqual(select["mode"], "shadow")
		self.assertTrue(select["done"])
		self.assertNotIn("error", select)
		self.assertNotIn("effective", select)
		self.assertTrue(self.candidates(version))

	def test_unknown_mode_at_start_is_off(self):
		with self.mode(None), patch.object(frappe, "logger") as logger:
			version = self.started().building_version
		lines = [str(call) for call in logger.return_value.error.call_args_list]
		self.assertEqual(len([line for line in lines if "pcal2_open_selector mode_unknown" in line]), 1)
		self.assertNotIn("select", self.checkpoint())
		row = self.run_full()
		self.assertNotIn("select", row.rebuild_checkpoint)
		self.assertEqual(_count(CANDIDATE_TABLE, self.company, version), 0)

	def test_downgrade_to_off_mid_select_stops_selector(self):
		"""The build ends as a plain full rebuild; the verdict `incomplete` is written by the flip."""
		self.walk(page_max=4)  # pages stay small, whatever other companies hold on the site
		expected = self.off_signature()
		version = self.started().building_version
		self.select_one_unit()
		for _ in range(60):  # units of the walk until the first candidates are stored
			if _count(CANDIDATE_TABLE, self.company, version):
				break
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		select = self.select()
		units = select["units"]
		self.assertFalse(select["done"])
		stored = _count(CANDIDATE_TABLE, self.company, version)
		self.assertGreater(stored, 0)
		with self.mode("off"):
			row = self.run_full()
		select = row.rebuild_checkpoint["select"]
		self.assertEqual((select["effective"], select["done"], select["units"]), ("off", True, units))
		self.assertNotIn("error", select)
		self.assertEqual(_count(CANDIDATE_TABLE, self.company, version), stored)  # no unit read after the key
		self.assertEqual(_signature(self.company, version), expected)
		with self.mode("off"):
			self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "incomplete")
		self.assertEqual((summary["mode_frozen"], summary["mode_effective"]), ("shadow", "off"))
		self.assertEqual(summary["counters"]["produced"], 0)  # the compare stopped with the selector

	def test_mode_off_has_no_select_key_and_runs_as_today(self):
		with self.mode("off"), patch.object(rebuild_reads, "outlier_terms_range") as sets:
			version = self.started().building_version
			row = self.run_full()
		self.assertNotIn("select", row.rebuild_checkpoint)
		self.assertNotIn("c2", row.rebuild_checkpoint)  # c2 is part of the selector switch
		sets.assert_not_called()
		self.assertEqual(_count(CANDIDATE_TABLE, self.company, version), 0)

	def test_missing_candidate_table_runs_as_off(self):
		real = frappe.db.table_exists

		def table_exists(doctype, *args, **kwargs):
			return False if doctype == DOCTYPE_CANDIDATE else real(doctype, *args, **kwargs)

		with self.mode("shadow"), patch("frappe.db.table_exists", table_exists):
			version = self.started().building_version
		self.assertNotIn("select", self.checkpoint())
		row = self.run_full()
		self.assertNotIn("select", row.rebuild_checkpoint)
		self.assertNotIn("c2", row.rebuild_checkpoint)
		self.assertEqual(_count(CANDIDATE_TABLE, self.company, version), 0)

	def test_build_without_select_key_runs_as_today(self):
		"""A build that started before the upgrade has no `select` key: no selector, no c2."""
		expected = self.off_signature()
		with self.mode("shadow"):
			version = self.started().building_version
		self.edit(lambda checkpoint: checkpoint.pop("select"))
		with (
			patch.object(rebuild_reads, "outlier_terms_range") as sets,
			patch.object(open_selector, "select_unit") as unit,
		):
			row = self.run_full()
		sets.assert_not_called()
		unit.assert_not_called()
		self.assertNotIn("select", row.rebuild_checkpoint)
		self.assertEqual(_count(CANDIDATE_TABLE, self.company, version), 0)
		self.assertEqual(_signature(self.company, version), expected)

	# --- the step -------------------------------------------------------------------------------------

	def test_select_runs_before_first_invoice_page(self):
		self.walk()
		self.started()
		self.run_until("invoices")
		events = []
		real_select, real_page = open_selector.select_unit, rebuild_reads.invoice_page

		def select(*args, **kwargs):
			events.append("select")
			return real_select(*args, **kwargs)

		def page(*args, **kwargs):
			events.append("page")
			return real_page(*args, **kwargs)

		with (
			patch.object(open_selector, "select_unit", select),
			patch.object(rebuild_reads, "invoice_page", page),
		):
			self.run_full()
		self.assertGreater(events.count("select"), 2)
		self.assertGreater(events.count("page"), 0)
		self.assertNotIn("select", events[events.index("page") :])

	def test_select_resume_same_set(self):
		self.walk()
		version = self.started().building_version
		self.run_full()
		expected = self.candidates(version)
		self.assertTrue(expected)
		_wipe(self.company)
		version = self.started().building_version
		self.run_until("invoices")
		self.assertEqual(self.maintenance_slice(version), rebuild.STOPPED)
		select = self.select()
		self.assertFalse(select["done"])
		self.assertEqual(select["units"], 1)
		self.run_full()
		self.assertTrue(self.select()["done"])
		self.assertGreater(self.select()["units"], 2)
		self.assertEqual(self.candidates(version), expected)

	def test_maintenance_stops_select_unit(self):
		self.walk()
		version = self.started().building_version
		self.run_until("invoices")
		self.enqueue.reset_mock()
		self.assertEqual(self.maintenance_slice(version), rebuild.STOPPED)
		self.assertEqual(self.select()["units"], 1)  # the unit in hand committed; no second one started
		self.enqueue.assert_not_called()
		self.assertTrue(switches.chain_stopped(self.company, "index"))

	def test_crash_mid_unit_rolls_back_rows_and_cursor(self):
		version = self.started().building_version
		self.run_until("invoices")
		before = self.select()
		real = open_selector.store

		def store_then_die(*args, **kwargs):
			real(*args, **kwargs)  # the rows are written, the commit never comes
			raise _Crash

		with patch.object(open_selector, "store", store_then_die), self.assertRaises(_Crash):
			self.slice_once()
		self.assertEqual(_count(CANDIDATE_TABLE, self.company, version), 0)
		self.assertEqual(self.select(), before)

	def test_deadlock_in_select_retried(self):
		version = self.started().building_version
		self.run_until("invoices")
		real, calls = open_selector.select_unit, []

		def flaky(*args, **kwargs):
			calls.append(1)
			if len(calls) == 1:
				raise frappe.QueryDeadlockError()
			return real(*args, **kwargs)

		with patch.object(open_selector, "select_unit", flaky):
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertEqual(len(calls), 2)
		select = self.select()
		self.assertEqual((select["done"], select["units"]), (True, 1))
		self.assertNotIn("error", select)  # a deadlock is no selector error: the unit ran again
		self.assertTrue(self.candidates(version))

	# --- dead units -----------------------------------------------------------------------------------

	def test_dead_select_unit_costs_one_resume_then_full_pass(self):
		self.walk()
		version = self.started().building_version
		self.run_until("invoices")
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		resumes = self.checkpoint().get("resumes", 0)
		self.kill_chain()
		self.assertTrue(rebuild.resume_if_dead(self.company))
		self.assertEqual(self.select()["dead_resumes"], 1)
		self.assertEqual(self.checkpoint().get("resumes", 0), resumes)
		with patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert:
			row = self.run_full()
		select = row.rebuild_checkpoint["select"]
		self.assertEqual((select["done"], select["error"]), (True, "DeadResume"))
		failed = [call for call in alert.call_args_list if call.args[0] == "open_selector_failed"]
		self.assertEqual(len(failed), 1)  # Design 6: a select DeadResume queues the alert (a c2 one does not)
		self.assertRegex(failed[0].args[2], metrics._MESSAGE)
		self.assertIsNone(row.error_code)
		self.run_to_flip()
		current = _state_row(self.company)
		self.assertEqual(current.build_version, version)
		self.assertNotEqual(current.error_code, "ResumeCap")
		self.assertEqual(_summary(self.company, version)["verdict"], "no_evidence")  # never `failed`

	def test_attributed_dead_resume_not_in_resumes(self):
		self.walk()
		for unit in ("select", "c2", "hist"):
			with self.subTest(dead_unit=unit):
				_wipe(self.company)
				self.started()
				if unit == "select":
					self.select_one_unit()
				elif unit == "c2":
					self.run_until("outliers")
				before = self.checkpoint().get("resumes", 0)
				self.kill_chain()
				self.assertTrue(rebuild.resume_if_dead(self.company))
				checkpoint = self.checkpoint()
				if unit == "select":
					self.assertEqual(checkpoint["select"]["dead_resumes"], 1)
				elif unit == "c2":
					self.assertEqual(checkpoint["c2"]["dead_resumes"], 1)
				self.assertEqual(checkpoint.get("resumes", 0), before + int(unit == "hist"))

	def test_second_dead_select_unit_counts_toward_resume_cap(self):
		"""The full-pass unit after a select death dies too: that death is a normal resume (RESUME_CAP can trip)."""
		self.walk()
		self.started()
		self.select_one_unit()
		for death in (1, 2):
			self.kill_chain()
			self.assertTrue(rebuild.resume_if_dead(self.company))  # no unit committed in between
			checkpoint = self.checkpoint()
			self.assertEqual(checkpoint["select"]["dead_resumes"], 1)
			self.assertEqual(checkpoint.get("resumes", 0), death - 1)

	def test_dead_resume_in_other_phase_not_counted_to_select(self):
		self.walk()
		with self.subTest(dead_unit="hist"):
			self.started()
			self.kill_chain()
			self.assertTrue(rebuild.resume_if_dead(self.company))
			self.assertEqual(self.select()["dead_resumes"], 0)
			self.assertEqual(self.checkpoint()["resumes"], 1)
		with self.subTest(dead_unit="full pass"):
			_wipe(self.company)
			self.started()
			self.run_until("invoices")
			for _ in range(60):
				if self.select()["done"]:
					break
				self.slice_once()
			self.assertTrue(self.select()["done"])
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)  # a full-pass unit
			self.assertEqual(self.phase(), "invoices")
			self.kill_chain()
			self.assertTrue(rebuild.resume_if_dead(self.company))
			self.assertEqual(self.select()["dead_resumes"], 0)
			self.assertEqual(self.checkpoint()["resumes"], 1)

	def test_maintenance_stop_does_not_count_dead_resume(self):
		self.walk()
		version = self.started().building_version
		self.run_until("invoices")
		self.assertEqual(self.maintenance_slice(version), rebuild.STOPPED)
		before = self.checkpoint().get("resumes", 0)
		self.kill_chain()
		with patch.object(jobs, "chain_job_status", return_value="finished"):
			self.assertTrue(rebuild.resume_if_dead(self.company))
		self.assertEqual(self.select()["dead_resumes"], 0)  # a stop for maintenance is no dead unit
		self.assertEqual(self.checkpoint().get("resumes", 0), before)

	# --- failures -------------------------------------------------------------------------------------

	def test_persist_failure_in_select_sets_select_error(self):
		self.started()
		self.run_until("invoices")

		def conflict(*args, **kwargs):
			raise writer.WriteConflict("lost")

		with patch.object(open_selector, "select_unit", conflict):
			self.assertEqual(self.slice_once(), rebuild.FAILED)
		select = self.select()
		self.assertEqual((select["done"], select["error"]), (True, "WriteConflict"))
		with patch.object(open_selector, "select_unit") as unit:  # a retried build skips the selector
			self.run_full()
		unit.assert_not_called()

	def test_error_code_label_select(self):
		self.started()
		self.run_until("invoices")

		def conflict(*args, **kwargs):
			raise writer.WriteConflict("lost")

		with patch.object(open_selector, "select_unit", conflict):
			self.assertEqual(self.slice_once(), rebuild.FAILED)
		row = _state_row(self.company)
		self.assertEqual((row.last_rebuild_outcome, row.error_code), (rebuild.FAILED, "WriteConflict@select"))

	def test_selector_error_isolated(self):
		expected = self.off_signature()
		with self.mode("shadow"):
			version = self.started().building_version

		def broken(*args, **kwargs):
			raise ValueError("broken")

		with (
			patch.object(open_selector, "select_unit", broken),
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
		):
			row = self.run_full()
		select = row.rebuild_checkpoint["select"]
		self.assertEqual((select["done"], select["error"]), (True, "ValueError"))
		self.assertEqual([call.args[0] for call in alert.call_args_list].count("open_selector_failed"), 1)
		self.assertIsNone(row.error_code)
		self.assertEqual(_count(CANDIDATE_TABLE, self.company, version), 0)
		self.assertEqual(_signature(self.company, version), expected)  # the full pass is the plain rebuild

	def test_selector_error_rolls_back_the_unit(self):
		"""The rows of the unit that failed are gone: the selector ends with the earlier units only."""
		self.walk()
		version = self.started().building_version
		self.select_one_unit()
		self.assertEqual(self.select()["units"], 1)
		real = open_selector.store

		def store_row_then_fail(company, build_version, candidates):
			real(company, build_version, {**candidates, (SI, "ROLLED-BACK"): "open"})
			raise ValueError("late")

		with patch.object(open_selector, "store", store_row_then_fail):
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertEqual(self.select()["error"], "ValueError")
		self.assertNotIn((SI, "ROLLED-BACK", "open"), self.candidates(version))
		self.assertEqual(self.select()["units"], 1)

	def test_select_error_log_class_only(self):
		name = f"{self.fx.prefix}-SECRET-VOUCHER"
		for error in (ValueError, writer.WriteConflict):
			with self.subTest(error=error.__name__):
				_wipe(self.company)
				self.started()
				self.run_until("invoices")

				def broken(*args, _error=error, **kwargs):
					raise _error(f"cannot read {name}")

				with (
					patch.object(open_selector, "select_unit", broken),
					patch.object(frappe, "logger") as logger,
				):
					self.slice_once()
				logged = " ".join(str(call) for call in logger.mock_calls)
				self.assertIn(error.__name__, logged)
				self.assertNotIn(name, logged)  # the class only, never the message

	def test_no_progress_ends_selector(self):
		"""A unit that leaves its cursor where it was ends the selector: the build goes on with the full pass."""
		self.walk()
		expected = self.off_signature()
		with self.mode("shadow"):
			version = self.started().building_version
		self.select_one_unit()
		real = open_selector.select_unit

		def stuck(company, cursor):
			unit = real(company, cursor)
			return replace(unit, cursor={**cursor, "done": False})

		with (
			patch.object(open_selector, "select_unit", stuck),
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
		):
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		select = self.select()
		self.assertEqual((select["done"], select["error"]), (True, "NoProgress"))
		self.assertEqual([call.args[0] for call in alert.call_args_list].count("open_selector_failed"), 1)
		self.run_to_flip()
		self.assertEqual(_signature(self.company, version), expected)
		self.assertEqual(_summary(self.company, version)["verdict"], "failed")

	def test_off_checkpoint_dead_unit_counts_as_a_resume(self):
		"""A build with no selector (mode off, or an old checkpoint) charges a dead unit to `resumes`, as before."""
		for phase in ("outliers", "invoices"):
			with self.subTest(phase=phase), self.mode("off"):
				_wipe(self.company)
				self.started()
				self.run_until(phase)
				before = self.checkpoint().get("resumes", 0)
				self.kill_chain()
				self.assertTrue(rebuild.resume_if_dead(self.company))
				checkpoint = self.checkpoint()
				self.assertEqual(checkpoint.get("resumes", 0), before + 1)
				self.assertNotIn("select", checkpoint)
				self.assertNotIn("c2", checkpoint)

	def test_frozen_off_build_never_reads_the_key(self):
		with self.mode("off"):
			self.started()
		with patch.object(switches, "open_selector_mode", side_effect=AssertionError("read")):
			self.run_full()

	def test_failure_before_the_unit_is_no_select_failure(self):
		"""A later unit of the slice that fails before it knows its phase must not end the selector."""
		self.walk()
		version = self.started().building_version
		self.run_until("invoices")
		real, calls = state.begin_write, []

		def flaky(*args, **kwargs):
			calls.append(1)
			if len(calls) == 2:  # the second unit of the slice, before its phase is read
				raise ValueError("early")
			return real(*args, **kwargs)

		with patch.object(state, "begin_write", flaky):
			self.assertEqual(rebuild.run_rebuild_slice(self.company, version), rebuild.FAILED)
		select = self.select()
		self.assertEqual(select["units"], 1)  # the first unit ran and committed
		self.assertFalse(select["done"])
		self.assertNotIn("error", select)

	def test_c2_error_log_class_only_and_label(self):
		name = f"{self.fx.prefix}-SECRET-VOUCHER"
		self.started()
		self.run_until("outliers")

		def broken(*args, **kwargs):
			raise writer.WriteConflict(f"cannot write {name}")

		with (
			patch.object(rebuild_reads, "outlier_rows_range", broken),
			patch.object(frappe, "logger") as logger,
		):
			self.assertEqual(self.slice_once(), rebuild.FAILED)
		logged = " ".join(str(call) for call in logger.mock_calls)
		self.assertIn("WriteConflict", logged)
		self.assertNotIn(name, logged)
		self.assertEqual(_state_row(self.company).error_code, "WriteConflict@c2")

	def test_timeout_propagates(self):
		self.started()
		self.run_until("invoices")

		def late(*args, **kwargs):
			raise TimeoutError

		with patch.object(open_selector, "select_unit", late), self.assertRaises(TimeoutError):
			self.slice_once()
		select = self.select()
		self.assertFalse(select["done"])
		self.assertNotIn("error", select)

	# --- sizing ---------------------------------------------------------------------------------------

	def test_unit_limit_resize_by_time(self):
		self.walk(limit=4)
		clock = _Clock()
		with (
			patch.object(rebuild, "SELECT_PAGE_MAX", 6),
			patch.object(rebuild, "SELECT_UNIT_TARGET_MS", 15_000),  # the numbers below are for a 15 s target
			patch.object(rebuild, "_clock", clock),
		):
			self.started()
			self.run_until("invoices")
			limits = []
			# 30 s for a full page of 4 -> 2; 5 s for a full page of 2 -> at most doubles to 4; 1 ms -> clamp 6
			with self.timed_select(clock, [30.0, 5.0, 0.001], rows=[4, 2, 4], examined=[4, 2, 4]):
				for _ in range(3):
					self.assertEqual(self.slice_once(), rebuild.CONTINUE)
					limits.append(self.select()["cursor"]["limit"])
		self.assertEqual(limits, [2, 4, 6])

	def test_scan_sized_by_examined_rate(self):
		self.walk(limit=4, scan=40)
		clock = _Clock()
		with (
			patch.object(rebuild, "SELECT_PAGE_MAX", 20),
			patch.object(rebuild, "SELECT_UNIT_TARGET_MS", 15_000),  # the numbers below are for a 15 s target
			patch.object(rebuild, "_clock", clock),
		):
			self.started()
			self.run_until("invoices")
			seen = []
			# dense (examined == rows), then sparse (examined = 10 x rows): scan follows ms per examined row
			with self.timed_select(clock, [7.5, 3.0, 0.8], rows=[4, 8, 16], examined=[4, 80, 16]):
				for _ in range(3):
					self.assertEqual(self.slice_once(), rebuild.CONTINUE)
					select = self.select()
					seen.append((select["cursor"]["limit"], select["cursor"]["scan"], select["next_ms"]))
		self.assertEqual([entry[:2] for entry in seen], [(8, 8), (16, 16), (20, 32)])
		self.assertAlmostEqual(seen[0][2], 15_000, delta=2)  # 8 rows x 1875 ms = 8 examined x 1875 ms
		self.assertAlmostEqual(seen[1][2], 6_000, delta=2)  # max(16 x 375, 16 x 37.5): the page rate
		self.assertAlmostEqual(
			seen[2][2], 1_600, delta=2
		)  # dense again: max(20 x 50, 32 x 50), the scan rate

	def test_scan_never_below_limit(self):
		self.walk(limit=8, scan=2)
		clock = _Clock()
		with patch.object(rebuild, "SELECT_PAGE_MAX", 20), patch.object(rebuild, "_clock", clock):
			self.started()
			self.run_until("invoices")
			with self.timed_select(clock, [0.001], rows=[8], examined=[8]):
				self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		cursor = self.select()["cursor"]
		self.assertEqual(
			(cursor["limit"], cursor["scan"]), (16, 16)
		)  # scan 2 x 2 = 4 would be below the page

	def test_first_unit_of_slice_never_skipped(self):
		self.walk()
		self.started()
		self.run_until("invoices")
		self.edit(lambda checkpoint: checkpoint["select"].update(next_ms=200_000))
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertEqual(self.select()["units"], 1)

	def test_skip_start_ends_slice(self):
		self.walk()
		clock = _Clock()
		version = self.started().building_version
		self.run_until("invoices")
		with (
			patch.object(rebuild, "time", SimpleNamespace(monotonic=clock)),
			patch.object(rebuild, "_clock", clock),
			patch.object(rebuild, "REBUILD_SLICE_S", 1000),  # the budget is not the reason the slice ends
			self.timed_select(clock, [260.0]),
			patch.object(open_selector, "store", wraps=open_selector.store) as store,
		):
			outcome = rebuild.run_rebuild_slice(self.company, version)
			self.assertEqual(outcome, rebuild.CONTINUE)
			self.assertEqual(
				self.select()["units"], 1
			)  # unit 1 took 260 s; unit 2 (predicted 65 s) did not start
			self.assertEqual(store.call_count, 1)
			stored = _count(CANDIDATE_TABLE, self.company, version)
			after = self.select()["cursor"]
			clock.now = 0.0
			with patch.object(rebuild, "REBUILD_SLICE_S", 0):  # one unit: the first of the slice always runs
				rebuild.run_rebuild_slice(self.company, version)
		self.assertEqual(self.select()["units"], 2)
		self.assertNotEqual(self.select()["cursor"], after)
		self.assertGreaterEqual(_count(CANDIDATE_TABLE, self.company, version), stored)

	# --- phase 2 ------------------------------------------------------------------------------------

	def test_phase2_reset_on_unknown_cursor_shape(self):
		"""A cursor of the open-only shape (a later release) in a build this code runs: back to the full pass."""
		expected = self.off_signature()
		with self.mode("off"):
			version = self.started().building_version
			self.run_until("invoices")
			self.edit(
				lambda checkpoint: checkpoint.update(
					cursor={"open": {"type": "", "no": ""}}, carry=[[SI, "X"]], done=5, total=99
				)
			)
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
			checkpoint = self.checkpoint()
			self.assertNotIn("open", checkpoint["cursor"])
			self.assertEqual(checkpoint["total"], rebuild_reads.invoice_count(self.company))
			self.assertIn("side", checkpoint["cursor"])
			self.assertNotIn([SI, "X"], checkpoint["carry"])
			self.run_full()
		self.assertEqual(_signature(self.company, version), expected)

	def test_phase_ms_accumulates(self):
		clock, reads = _Clock(), []

		def stepping():
			reads.append(1)
			return clock.step(0.25)  # each read moves the clock a quarter second

		with self.mode("shadow"), patch.object(rebuild, "_clock", stepping):
			self.started()
			hist_units = 0
			while self.phase() == "hist":
				self.slice_once()
				hist_units += 1
			phase_ms = self.checkpoint()["phase_ms"]
			self.assertEqual(phase_ms, {"hist": 250 * hist_units})  # two reads a unit: one step
			before, outlier_units = len(reads), 0
			while self.phase() == "outliers":
				self.slice_once()
				outlier_units += 1
			phase_ms = self.checkpoint()["phase_ms"]
			# a unit reads the clock at its start and its end, and a c2 unit twice in between (the one clock of the sizing)
			self.assertEqual(
				(phase_ms["hist"], phase_ms["outliers"]),
				(250 * hist_units, 250 * (len(reads) - before - outlier_units)),
			)
			self.run_full()
		phase_ms = self.checkpoint()["phase_ms"]
		self.assertEqual(set(phase_ms), {"hist", "outliers", "select", "invoices", "others"})
		self.assertTrue(all(isinstance(value, int) and value > 0 for value in phase_ms.values()))

	# --- review cycle 1: prior of the first unit, company-path fallback, budget, mode_unknown ---------

	def test_first_select_unit_has_a_prior(self):
		"""M4: `select.next_ms` starts at the 45 s prior, so a first select unit started late in a slice is skipped."""
		self.started()
		self.assertEqual(self.select()["next_ms"], SELECT_FIRST_UNIT_MS)
		clock = _Clock()
		real = rebuild_reads.invoice_count

		def count(*args, **kwargs):  # the last unit of phase 1b: it is slow
			clock.now += 230.0
			return real(*args, **kwargs)

		self.run_until("outliers")
		with (
			patch.object(rebuild, "time", SimpleNamespace(monotonic=clock)),
			patch.object(rebuild_reads, "invoice_count", count),
			patch.object(rebuild, "REBUILD_SLICE_S", 1000),  # the budget is not the reason the slice ends
			patch.object(open_selector, "select_unit", wraps=open_selector.select_unit) as unit,
		):
			outcome = rebuild.run_rebuild_slice(self.company, _state_row(self.company).building_version)
		self.assertEqual(outcome, rebuild.CONTINUE)
		self.assertEqual(self.phase(), "invoices")
		unit.assert_not_called()  # 230 s + 1.5 x 45 s do not fit in the job timeout: the slice ends first
		self.assertEqual(self.select().get("units", 0), 0)

	def test_dead_company_unit_makes_the_next_build_take_the_walk(self):
		"""M5: a select unit that died on the company path is followed by a build that walks (C3-SWP-d)."""
		version = self.started().building_version
		self.run_until("invoices")
		self.kill_chain()
		self.assertTrue(rebuild.resume_if_dead(self.company))
		self.run_to_flip()
		dead = _summary(self.company, version)
		self.assertEqual(dead["verdict"], "no_evidence")
		self.assertEqual(
			(dead["counters"]["select_error"], dead["counters"]["path"]), ("DeadResume", "company")
		)
		walked = self.started(reason="periodic").building_version
		row = self.run_past_select()
		select = row.rebuild_checkpoint["select"]
		self.assertEqual(select["fallback"], "walk_after_dead_company")
		self.assertEqual(select["cursor"]["path"], "walk")
		self.run_to_flip()
		summary = _summary(self.company, walked)
		self.assertEqual(summary["verdict"], "clean")
		self.assertEqual(
			(summary["counters"]["fallback"], summary["counters"]["path"]), (select["fallback"], "walk")
		)
		for _ in range(
			2
		):  # m-3: the walk build has no select error, but the last three rows still hold the dead unit
			again_walk = self.started(reason="periodic").building_version
			self.run_to_flip()
			held = _summary(self.company, again_walk)
			self.assertEqual(
				(held["counters"]["fallback"], held["counters"]["path"]), ("walk_after_dead_company", "walk")
			)
		chosen = self.started(reason="periodic").building_version  # three walk builds later: the company path
		self.run_to_flip()
		again = _summary(self.company, chosen)
		self.assertEqual((again["counters"]["fallback"], again["counters"]["path"]), ("", "company"))
		self.assertEqual(self.candidates(chosen), self.candidates(walked))  # the same set on both paths

	def test_company_read_timeout_makes_the_next_build_take_the_walk(self):
		"""N1: a timed-out company read rolls its unit back (no cursor); the summary still says `company`, so the next build walks."""
		version = self.started().building_version
		with patch.object(open_selector, "company_read", side_effect=open_selector.CompanyReadTimeout):
			self.run_to_flip()
		failed = _summary(self.company, version)
		self.assertEqual(failed["verdict"], "failed")
		self.assertEqual(
			(failed["counters"]["select_error"], failed["counters"]["path"]),
			("CompanyReadTimeout", "company"),
		)
		walked = self.started(reason="periodic").building_version
		self.run_to_flip()
		summary = _summary(self.company, walked)
		self.assertEqual(summary["verdict"], "clean")
		self.assertEqual(
			(summary["counters"]["fallback"], summary["counters"]["path"]),
			("walk_after_dead_company", "walk"),
		)

	def test_budget_ends_selector_with_no_evidence(self):
		"""M7: examined entries over the budget (or select time over it) end the selector; the verdict is not `clean`."""
		self.walk()
		clock = _Clock()
		for name, patches in (
			("examined", {"SELECT_BUDGET_FACTOR": 0, "SELECT_BUDGET_MIN": 0}),
			("ms", {"SELECT_BUDGET_MS": 1_000}),
		):
			with self.subTest(budget=name):
				_wipe(self.company)
				clock.now = 0.0
				patched = [patch.object(rebuild, key, value) for key, value in patches.items()]
				for patcher in patched:
					patcher.start()
				try:
					version = self.started().building_version
					self.run_until("invoices")
					with (
						patch.object(rebuild, "_clock", clock),
						self.timed_select(clock, [5.0], rows=[4], examined=[4]),
						patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
					):
						self.assertEqual(self.slice_once(), rebuild.CONTINUE)
					select = self.select()
					self.assertEqual((select["done"], select["error"]), (True, "Budget"))
					self.assertEqual(select["units"], 1)
					failed = [call for call in alert.call_args_list if call.args[0] == "open_selector_failed"]
					self.assertEqual(len(failed), 1)
					self.assertIn("class=Budget phase=select", failed[0].args[2])
					self.assertRegex(failed[0].args[2], metrics._MESSAGE)
					self.run_to_flip()
					summary = _summary(self.company, version)
					self.assertEqual(summary["verdict"], "no_evidence")
					self.assertEqual(summary["counters"]["select_error"], "Budget")
				finally:
					for patcher in patched:
						patcher.stop()

	def test_budget_follows_the_real_company_row_count(self):
		"""N2: the entry budget is sized from the company's real row count, not from the company-path cap."""
		self.walk()
		for entries, over in ((5_000_000, False), (10, True)):
			with self.subTest(company_entries=entries):
				_wipe(self.company)
				clock = _Clock()
				self.started()
				self.run_until("invoices")
				with (
					patch.object(open_selector, "company_entries", return_value=entries),
					patch.object(rebuild, "_clock", clock),
					self.timed_select(clock, [0.5], rows=[4], examined=[20_000_000]),
				):
					self.assertEqual(self.slice_once(), rebuild.CONTINUE)
				select = self.select()
				self.assertEqual(select["company_entries"], entries)
				self.assertEqual(select.get("error"), "Budget" if over else None)

	def prior_summary(
		self, build_version: int, phase2_ms: int, flipped_at: datetime, verdict="clean", mode="shadow"
	) -> None:
		"""A Build Summary row of this company, as an earlier build left it (committed)."""
		numbers = {"mode_frozen": mode, "mode_effective": mode, "phase2_ms": phase2_ms}
		build_summary._insert(self.company, build_version, verdict, numbers, [], flipped_at)
		frappe.db.commit()

	def test_budget_ms_floor_without_row(self):
		"""a company with no Build Summary row gets the fixed `SELECT_BUDGET_MS` alone."""
		_wipe(self.company)
		self.started()
		self.assertEqual(self.select()["budget_ms"], SELECT_BUDGET_MS)

	def test_budget_ms_follows_last_phase2(self):
		"""budget = max(floor, SELECT_BUDGET_SHARE x last phase 2), so a select the `slow` rule accepts is not stopped."""
		self.walk()
		_wipe(self.company)
		self.prior_summary(1, 900 * 60_000, NOW)  # 900 min of phase 2: a 10 % selector may take 90 min
		clock = _Clock()
		self.started()
		self.run_until("invoices")
		self.assertEqual(self.select()["budget_ms"], int(SELECT_BUDGET_SHARE * 900 * 60_000))
		with (
			patch.object(rebuild, "_clock", clock),
			self.timed_select(clock, [30 * 60.0], rows=[4], examined=[4]),
		):
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		select = self.select()
		self.assertGreater(select["ms"], SELECT_BUDGET_MS)  # the 30 min are over the old fixed budget
		self.assertNotEqual(select.get("error"), "Budget")
		self.assertFalse(select["done"] and select.get("error"))

	def test_budget_ms_ends_a_select_over_the_scaled_budget(self):
		"""the scaled budget still ends a select that is over it (no prior row of a small phase 2 lifts it)."""
		self.walk()
		_wipe(self.company)
		self.prior_summary(1, 100 * 60_000, NOW)  # 100 min x 10 % = 10 min: the 20 min floor wins
		clock = _Clock()
		self.started()
		self.run_until("invoices")
		self.assertEqual(self.select()["budget_ms"], SELECT_BUDGET_MS)
		with (
			patch.object(rebuild, "_clock", clock),
			self.timed_select(clock, [21 * 60.0], rows=[4], examined=[4]),
		):
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertEqual(self.select().get("error"), "Budget")

	def test_budget_ms_ignores_open_only_rows(self):
		"""only a full pass sets it; a newer `on` row (an open-only phase 2, small) is skipped."""
		_wipe(self.company)
		self.prior_summary(1, 900 * 60_000, NOW - timedelta(days=2), mode="shadow")
		self.prior_summary(2, 5 * 60_000, NOW - timedelta(days=1), mode="on")
		self.started()
		self.assertEqual(self.select()["budget_ms"], 5_400_000)

	def test_budget_ms_is_in_the_build_summary(self):
		"""m-1: the budget of the build is a Build Summary counter, so an operator can tell the floor from a scaled one."""
		self.walk()
		_wipe(self.company)
		self.prior_summary(1, 900 * 60_000, NOW)
		version = self.started().building_version
		self.run_to_flip()
		self.assertEqual(_summary(self.company, version)["counters"]["select_budget_ms"], 5_400_000)

	def test_budget_ms_read_failure_is_the_floor(self):
		"""m-2: a failed budget read (a bad counters text) is logged by class only and the build starts on the floor."""
		_wipe(self.company)
		self.prior_summary(1, 900 * 60_000, NOW)
		with (
			patch.object(rebuild, "_phase2_ms", side_effect=OverflowError("secret-company-name")),
			patch.object(frappe, "logger") as logger,
		):
			version = self.started().building_version
		self.assertEqual(self.select()["budget_ms"], SELECT_BUDGET_MS)
		lines = [call.args[0] % call.args[1:] for call in logger.return_value.error.call_args_list]
		self.assertEqual(
			[line for line in lines if "budget_read_failed" in line],
			["pcal2_open_selector budget_read_failed class=OverflowError"],
		)
		self.assertFalse([line for line in lines if "secret-company-name" in line])
		self.run_to_flip()
		self.assertIsNotNone(_summary(self.company, version))

	def test_budget_ms_reads_only_this_company_and_version(self):
		"""m-4: a row of another company or of another selector version does not set the budget."""
		other = f"{self.company}-other"
		self.addCleanup(_wipe, other)
		_wipe(self.company)
		self.prior_summary(1, 900 * 60_000, NOW)
		build_summary._insert(
			other, 1, "clean", {"mode_frozen": "shadow", "mode_effective": "shadow", "phase2_ms": 9_000 * 60_000},
			[], NOW,
		)  # fmt: skip
		frappe.db.commit()
		self.started()
		self.assertEqual(self.select()["budget_ms"], 5_400_000)  # not 54 min x 10 of the other company
		frappe.db.sql(
			f"UPDATE `{SUMMARY_TABLE}` SET selector_version = %s WHERE company = %s",
			(SELECTOR_VERSION + 1, self.company),
		)
		frappe.db.commit()
		self.assertEqual(rebuild._select_budget_ms(self.company), SELECT_BUDGET_MS)

	def test_budget_ms_looks_back_a_bounded_number_of_rows(self):
		"""m-4: only the newest `SELECT_BUDGET_LOOKBACK_ROWS` rows are read: a full-pass row behind them is not found."""
		_wipe(self.company)
		self.prior_summary(1, 900 * 60_000, NOW - timedelta(days=100))
		for number in range(SELECT_BUDGET_LOOKBACK_ROWS - 1):  # rows with no phase 2, newer
			self.prior_summary(2 + number, 0, NOW - timedelta(days=50 - number), verdict="failed")
		self.assertEqual(rebuild._select_budget_ms(self.company), 5_400_000)  # the 20th row is still read
		self.prior_summary(99, 0, NOW - timedelta(days=1), verdict="failed")
		self.assertEqual(rebuild._select_budget_ms(self.company), SELECT_BUDGET_MS)  # now 21 rows deep

	def test_budget_ms_is_read_once_and_frozen(self):
		"""the newest row WITH a phase 2 sets it at the start; a later row does not move it in the build."""
		_wipe(self.company)
		self.prior_summary(1, 900 * 60_000, NOW - timedelta(days=2))
		self.prior_summary(2, 0, NOW - timedelta(days=1), verdict="failed")  # no real phase 2: skipped
		self.started()
		self.assertEqual(self.select()["budget_ms"], 5_400_000)
		self.prior_summary(3, 2_000 * 60_000, NOW)  # a newer row appears mid-build
		self.run_until("invoices")
		self.slice_once()
		self.assertEqual(self.select()["budget_ms"], 5_400_000)

	def test_a_stopped_entry_count_does_not_fail_the_select(self):
		"""m-2: the count of the walk budget is capped; when it stops, the capped path count sizes the budget."""
		self.walk()
		self.started()
		self.run_until("invoices")
		with patch.object(open_selector, "company_entries", return_value=None):
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		select = self.select()
		self.assertFalse(select.get("error"))
		self.assertEqual(select["company_entries"], select["cursor"]["company_rows"])

	def test_budget_never_ends_a_finished_selector(self):
		"""The company path is one unit: it is done when the budget is looked at, so no `Budget` and a clean verdict."""
		with (
			patch.object(rebuild, "SELECT_BUDGET_FACTOR", 0),
			patch.object(rebuild, "SELECT_BUDGET_MIN", 0),
			patch.object(rebuild, "SELECT_BUDGET_MS", 0),
		):
			version = self.started().building_version
			self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "clean")
		self.assertEqual(summary["counters"]["select_error"], "")

	def test_unknown_mode_is_alerted_and_counted(self):
		"""m6: a mistyped key value ends in one `open_selector_failed` alert and `mode_unknown` in the summary."""
		with self.mode(None), patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert:
			version = self.started().building_version
		failed = [call for call in alert.call_args_list if call.args[0] == "open_selector_failed"]
		self.assertEqual(len(failed), 1)
		self.assertIn("mode_unknown", failed[0].args[2])
		self.assertRegex(failed[0].args[2], metrics._MESSAGE)
		self.assertEqual(self.checkpoint()["mode_unknown"], 1)
		self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "no_select")
		self.assertEqual(summary["counters"]["mode_unknown"], 1)

	def test_select_error_is_a_summary_counter(self):
		"""M3: the class that ended the selector is in the Build Summary counters."""
		version = self.started().building_version

		def broken(*args, **kwargs):
			raise ValueError("broken")

		with patch.object(open_selector, "select_unit", broken):
			self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "failed")
		self.assertEqual(summary["counters"]["select_error"], "ValueError")

	def test_database_error_alert_has_errno(self):
		"""m5: an alert for a database error names the error number next to the class, never the text."""
		name = f"{self.fx.prefix}-SECRET-VOUCHER"
		self.started()
		self.run_until("invoices")

		def broken(*args, **kwargs):
			raise frappe.db.ProgrammingError(1146, f"Table 'x' doesn't exist {name}")

		with (
			patch.object(open_selector, "select_unit", broken),
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
		):
			self.slice_once()
		failed = [call for call in alert.call_args_list if call.args[0] == "open_selector_failed"]
		self.assertEqual(len(failed), 1)
		self.assertIn("class=ProgrammingError errno=1146 phase=select", failed[0].args[2])
		self.assertNotIn(name, failed[0].args[2])


class _Lines(logging.Handler):
	"""The lines of a logger, kept in a list."""

	def __init__(self):
		super().__init__(logging.DEBUG)
		self.lines = []

	def emit(self, record):
		self.lines.append(record.getMessage())


# The counters of a Build Summary row (Design 11).
SUMMARY_COUNTERS = (
	"wall_ms", "busy_ms", "slices", "units", "stopped", "resumes", "mode_frozen", "mode_effective", "fallback",
	"path", "company_rows", "hist_ms", "outliers_ms", "c2_units", "c2_unit_max_ms", "c2_error",
	"c2_dead_resumes", "select_ms", "select_pages", "select_rows", "rows_examined", "select_unit_max_ms",
	"doubled", "aggregated", "null_rows", "candidates", "candidate_ple_rows", "built", "produced", "missing",
	"late", "deferred", "misses", "miss_overflow", "outlier_diff", "compare_error", "phase2_ms", "replay_ms",
	"select_error", "mark_error", "mode_unknown", "company_entries", "select_budget_ms",
	"open_units", "open_built", "open_unit_max_ms", "open_fallback", "open_ms", "held_by",
)  # fmt: skip


class ShadowCase(RebuildBase):
	"""The shadow compare of the full pass, late and deferred changes of the replay, the flip's verdict."""

	prefix_tag = "shadow"

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		si = fx.invoice(amount=100, terms=2)
		fx.payment_entry(si, amount=25, term=f"{fx.prefix}-Term-1")
		fx.invoice(terms=0, due_date=add_days(fx.today, 600))  # an outlier term
		fx.invoice(side="Payable", terms=2)
		fx.journal_entry()

	def setUp(self) -> None:
		super().setUp()
		self.since = str(now_datetime())
		self.enterContext(patch.object(switches, "open_selector_mode", return_value="shadow"))
		self.addCleanup(switches.consume_chain_stopped, self.company, "index")

	# --- helpers --------------------------------------------------------------------------------------

	def party_invoice(self, **fields):
		"""An invoice of its own party, committed; return (invoice, party)."""
		party = self.fx._make_party("Customer", f"S{uuid4().hex[:8]}")
		invoice = self.fx.invoice(customer=party, terms=0, **fields)
		frappe.db.commit()
		return invoice, party

	def age(self, *invoices) -> None:
		"""Put the ledger rows of the vouchers 10 hours back: outside the overlap the replay re-reads."""
		then = now_datetime() - timedelta(hours=10)
		frappe.db.sql(
			"UPDATE `tabPayment Ledger Entry` SET creation = %s, modified = %s WHERE company = %s "
			"AND voucher_no IN %s",
			(then, then, self.company, tuple(invoice.name for invoice in invoices)),
		)
		frappe.db.commit()

	def touch(self, invoice) -> None:
		"""A ledger change after the build started: the replay reads it."""
		now = now_datetime()
		frappe.db.sql(
			"UPDATE `tabPayment Ledger Entry` SET creation = %s, modified = %s WHERE company = %s "
			"AND voucher_no = %s",
			(now, now, self.company, invoice.name),
		)
		frappe.db.commit()

	@staticmethod
	def hide(*invoices):
		"""The selector 'misses' these invoices: `store` leaves them out of the candidate table."""
		real = open_selector.store
		hidden = {(SI, invoice.name) for invoice in invoices}

		def store(company, build_version, candidates):
			return real(
				company, build_version, {key: why for key, why in candidates.items() if key not in hidden}
			)

		return patch.object(open_selector, "store", store)

	def reasons(self, version: int) -> dict:
		frappe.db.rollback()
		rows = frappe.db.sql(
			f"SELECT voucher_no, reason FROM `{CANDIDATE_TABLE}` WHERE company = %s AND build_version = %s "
			"AND reason IN ('miss', 'late', 'deferred')",
			(self.company, version),
		)
		return dict(rows)

	def alerts(self, spy, kind: str) -> list:
		return [call for call in spy.call_args_list if call.args[0] == kind]

	def error_logs(self, kind: str) -> list:
		frappe.db.rollback()
		return frappe.get_all(
			"Error Log",
			filters={"method": metrics.error_title(kind), "creation": (">=", self.since)},
			fields=["name", "error"],
		)

	def off_signature(self) -> list:
		with patch.object(switches, "open_selector_mode", return_value="off"):
			version = self.started().building_version
			self.run_to_flip()
		signature = _signature(self.company, version)
		_wipe(self.company)
		return signature

	def flip_with(self, *hidden) -> int:
		"""A shadow first fill that flips; the hidden invoices are 'missed' by the selector. Return its version."""
		with self.hide(*hidden):
			version = self.started().building_version
			self.run_to_flip()
		return version

	# --- the compare ----------------------------------------------------------------------------------

	def test_shadow_no_miss_on_clean_data(self):
		with patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert:
			version = self.started().building_version
			self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertIsNotNone(summary, "the flip wrote no Build Summary row")
		counters = summary["counters"]
		self.assertEqual(summary["verdict"], "clean")
		for name in ("misses", "late", "deferred", "outlier_diff"):
			self.assertEqual(counters[name], 0, name)
		self.assertGreater(counters["produced"], 0)
		self.assertEqual(self.alerts(alert, "open_selector_miss"), [])
		self.assertEqual(self.error_logs("open_selector_miss"), [])

	def test_shadow_true_miss_decided_at_flip(self):
		missed, _ = self.party_invoice()
		self.age(missed)
		with patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert:
			version = self.flip_with(missed)
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "miss")
		self.assertEqual((summary["counters"]["misses"], summary["counters"]["late"]), (1, 0))
		self.assertEqual(summary["sample"], [[SI, missed.name]])
		self.assertEqual(self.reasons(version), {missed.name: "miss"})
		sent = self.alerts(alert, "open_selector_miss")
		self.assertEqual(len(sent), 1)
		message = sent[0].args[2]
		self.assertTrue(metrics._MESSAGE.fullmatch(message), message)
		self.assertLessEqual(len(message), 120)
		self.assertNotIn(missed.name, message)
		self.assertNotIn(self.company, message)
		rows = self.error_logs("open_selector_miss")
		self.assertEqual(len(rows), 1)
		self.assertNotIn(missed.name, rows[0].error)

	def test_no_voucher_name_in_file_log(self):
		missed, _ = self.party_invoice()
		self.age(missed)
		handler, logger = _Lines(), frappe.logger("payment_calendar")
		old_level = logger.level
		logger.addHandler(handler)
		logger.setLevel(logging.DEBUG)
		self.addCleanup(logger.removeHandler, handler)
		self.addCleanup(logger.setLevel, old_level)
		self.flip_with(missed)
		self.assertTrue(handler.lines)
		self.assertEqual([line for line in handler.lines if missed.name in line], [])

	def test_late_only_when_replay_built_it(self):
		built, _ = self.party_invoice()
		left, _ = self.party_invoice()
		self.age(built, left)
		with self.hide(built, left):
			version = self.started().building_version
			self.run_past_select()
			self.touch(built)  # changed after `select.done`: the replay reads and builds it
			self.run_to_flip()
		self.assertEqual(self.reasons(version), {built.name: "late", left.name: "miss"})
		counters = _summary(self.company, version)["counters"]
		self.assertEqual((counters["late"], counters["misses"]), (1, 1))

	def test_deferred_party_miss_classified_deferred(self):
		missed, party = self.party_invoice()
		doomed = self.fx.invoice(customer=party, terms=0)
		frappe.db.commit()
		self.age(missed)
		with self.hide(missed), patch.object(delta, "SOURCE3_PARTY_ROWS", 0):
			version = self.started().building_version
			self.run_past_select()
			self.fx.cancel_with_payment_unlink(doomed)
			frappe.db.commit()
			self.enqueue.reset_mock()
			self.run_to_flip()
		self.assertEqual(self.reasons(version), {missed.name: "deferred"})
		summary = _summary(self.company, version)
		self.assertEqual(summary["counters"]["deferred"], 1)
		self.assertEqual(summary["counters"]["misses"], 0)
		self.assertNotEqual(summary["verdict"], "miss")
		self.assertEqual(
			len([c for c in self.enqueue.call_args_list if c.args[0].endswith("job_reconcile")]), 1
		)

	def test_summary_without_table_writes_nothing_and_logs_nothing(self):
		real = frappe.db.table_exists

		def table_exists(doctype, *args, **kwargs):
			return False if doctype == DOCTYPE_BUILD_SUMMARY else real(doctype, *args, **kwargs)

		handler, logger = _Lines(), frappe.logger("payment_calendar")
		logger.addHandler(handler)
		self.addCleanup(logger.removeHandler, handler)
		with patch("frappe.db.table_exists", table_exists):
			version = self.started().building_version
			row = self.run_to_flip()
		self.assertEqual(row.build_version, version)
		self.assertEqual([line for line in handler.lines if "pcal2_summary" in line], [])
		self.assertIsNone(_summary(self.company, version))

	def test_deferred_marking_stops_at_its_time_cap(self):
		"""Settling `miss` rows runs inside the flip: past the cap the rest stay `miss` (the safe side)."""
		missed, party = self.party_invoice()
		open_selector.record_missing(self.company, 7, [(SI, missed.name)])
		with patch.object(open_selector, "DEFERRED_MARK_MAX_S", 0):
			self.assertEqual(open_selector.mark_deferred(self.company, 7, [("Customer", party)]), 0)
		self.assertEqual(open_selector.miss_counts(self.company, 7)["miss"], 1)
		self.assertEqual(open_selector.mark_deferred(self.company, 7, [("Customer", party)]), 1)
		self.assertEqual(open_selector.miss_counts(self.company, 7)["deferred"], 1)

	def test_miss_overflow_is_a_miss(self):
		missed, _ = self.party_invoice()
		self.age(missed)
		with patch.object(open_selector, "MISS_KEYS_MAX", 0):
			version = self.flip_with(missed)
		summary = _summary(self.company, version)
		self.assertEqual((summary["counters"]["misses"], summary["counters"]["miss_overflow"]), (0, 1))
		self.assertEqual(summary["verdict"], "miss")

	def test_recorded_again_is_no_overflow(self):
		"""`record_missing` returns (stored, overflow): a key that the table holds already is neither."""
		result = voucher_build.BuildResult(
			voucher_keys=((SI, "X-1"),),
			items=({"voucher_type": SI, "voucher_no": "X-1"},),
			outlier_keys=(),
			outliers=(),
			breaches=(),
			window_unknown=(),
		)
		select = {}
		for _ in range(2):
			rebuild._shadow_missing(self.company, 7, select, result)
		self.assertEqual((select["missing"], select.get("miss_overflow", 0)), (2, 0))
		self.assertEqual(open_selector.miss_counts(self.company, 7)["miss"], 1)

	def test_miss_rows_running_count_goes_to_record_missing(self):
		"""m11: the chunk counts the build's miss rows from the checkpoint, not from the table (`select.miss_rows`)."""

		def result_of(*names):
			return voucher_build.BuildResult(
				voucher_keys=tuple((SI, name) for name in names),
				items=tuple({"voucher_type": SI, "voucher_no": name} for name in names),
				outlier_keys=(),
				outliers=(),
				breaches=(),
				window_unknown=(),
			)

		select = {}
		with patch.object(open_selector, "record_missing", wraps=open_selector.record_missing) as spy:
			rebuild._shadow_missing(self.company, 7, select, result_of("X-1", "X-2"), held=0)
			rebuild._shadow_missing(self.company, 7, select, result_of("X-3"), held=select["miss_rows"])
		self.assertEqual([call.args[3] for call in spy.call_args_list], [0, 2])
		self.assertEqual(select["miss_rows"], 3)
		self.assertEqual(open_selector.miss_counts(self.company, 7)["miss"], 3)

	def test_mark_replayed_ignores_other_builds(self):
		open_selector.record_missing(self.company, 7, [(SI, "X-1")])
		open_selector.record_missing(self.company, 8, [(SI, "X-1")])
		self.assertEqual(open_selector.mark_replayed(self.company, 7, [(SI, "X-1")]), 1)
		self.assertEqual(open_selector.miss_counts(self.company, 7)["late"], 1)
		self.assertEqual(open_selector.miss_counts(self.company, 8), {"miss": 1, "late": 0, "deferred": 0})

	def test_compare_skipped_after_select_error(self):
		def broken(*args, **kwargs):
			raise ValueError("broken")

		with patch.object(open_selector, "select_unit", broken):
			version = self.started().building_version
			self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "failed")
		self.assertEqual(summary["counters"]["produced"], 0)
		self.assertEqual(self.reasons(version), {})

	def test_compare_error_isolated(self):
		expected = self.off_signature()
		name = f"{self.fx.prefix}-SECRET-VOUCHER"

		def broken(*args, **kwargs):
			raise ValueError(f"cannot read {name}")

		handler, logger = _Lines(), frappe.logger("payment_calendar")
		logger.addHandler(handler)
		self.addCleanup(logger.removeHandler, handler)
		with (
			patch.object(open_selector, "is_candidate", broken),
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
		):
			version = self.started().building_version
			self.run_to_flip()
		self.assertEqual(_signature(self.company, version), expected)  # the full pass is the plain rebuild
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "failed")
		self.assertEqual(summary["counters"]["compare_error"], "ValueError")
		self.assertEqual(len(self.alerts(alert, "open_selector_failed")), 1)
		self.assertEqual([line for line in handler.lines if name in line], [])

	def test_compare_stops_when_the_key_goes_off(self):
		"""`select.effective` is lowered by `_unit_mode`: the compare reads it for every chunk (Design 1)."""
		version = self.started().building_version
		self.run_past_select()
		with patch.object(open_selector, "is_candidate", wraps=open_selector.is_candidate) as probe:
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)  # one chunk of the full pass, compared
			self.assertGreater(probe.call_count, 0)
			probe.reset_mock()
			with patch.object(switches, "open_selector_mode", return_value="off"):
				self.run_to_flip()
			probe.assert_not_called()
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "incomplete")
		self.assertEqual(summary["mode_effective"], "off")

	# --- the outlier canary ---------------------------------------------------------------------------

	def tamper_outlier(self, version: int) -> str:
		"""Move the due date of one Outlier Term row of phase 1b; return its invoice."""
		frappe.db.rollback()
		rows = frappe.db.sql(
			f"SELECT name, invoice FROM `{OUTLIER_TABLE}` WHERE company = %s AND build_version = %s LIMIT 1",
			(self.company, version),
		)
		self.assertTrue(rows, "the fixture has no outlier term")
		frappe.db.sql(
			f"UPDATE `{OUTLIER_TABLE}` SET due_date = DATE_ADD(due_date, INTERVAL 1 DAY) WHERE name = %s",
			(rows[0][0],),
		)
		frappe.db.commit()
		return rows[0][1]

	def test_outlier_diff_detected(self):
		version = self.started().building_version
		self.run_until("invoices")
		self.tamper_outlier(version)
		self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertGreaterEqual(summary["counters"]["outlier_diff"], 1)
		self.assertEqual(summary["verdict"], "miss")
		self.assertEqual(len(self.error_logs("open_selector_miss")), 1)

	def test_outlier_diff_skips_invoice_changed_during_build(self):
		version = self.started().building_version
		self.run_until("invoices")
		invoice = self.tamper_outlier(version)
		frappe.db.sql(
			"UPDATE `tabSales Invoice` SET modified = %s WHERE name = %s", (now_datetime(), invoice)
		)
		frappe.db.commit()
		self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertEqual(summary["counters"]["outlier_diff"], 0)
		self.assertEqual(summary["verdict"], "clean")

	def test_one_alert_per_build(self):
		first, _ = self.party_invoice()
		second, _ = self.party_invoice()
		self.age(first, second)
		with patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert:
			with self.hide(first, second):
				version = self.started().building_version
				self.run_until("invoices")
				self.tamper_outlier(version)
				self.run_to_flip()
		self.assertEqual(len(self.alerts(alert, "open_selector_miss")), 1)
		self.assertEqual(len(self.error_logs("open_selector_miss")), 1)

	# --- the summary ----------------------------------------------------------------------------------

	def test_summary_row_written_at_flip(self):
		version = self.started().building_version
		self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertEqual(summary["selector_version"], SELECTOR_VERSION)
		self.assertEqual((summary["mode_frozen"], summary["mode_effective"]), ("shadow", "shadow"))
		self.assertIsNotNone(summary["flipped_at"])
		self.assertEqual(set(SUMMARY_COUNTERS) - set(summary["counters"]), set())
		counters = summary["counters"]
		self.assertEqual(counters["path"], "company")
		self.assertGreater(counters["wall_ms"], 0)
		self.assertGreater(counters["phase2_ms"], 0)
		self.assertGreater(counters["select_ms"], 0)
		self.assertGreater(counters["built"], 0)
		self.assertGreater(counters["replay_ms"], 0)
		self.assertEqual(counters["mode_frozen"], "shadow")
		self.assertTrue(set(counters) >= {"slices", "units", "candidates", "candidate_ple_rows", "replay_ms"})
		self.assertFalse({"verdict", "counters", "summary"} & set(state.STATE_COLUMNS))
		self.assertIsNone(_state_row(self.company).rebuild_checkpoint)

	def test_mode_off_summary_is_no_select(self):
		with patch.object(switches, "open_selector_mode", return_value="off"):
			version = self.started().building_version
			self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "no_select")
		self.assertEqual((summary["mode_frozen"], summary["mode_effective"]), ("off", "off"))
		self.assertEqual(summary["counters"]["produced"], 0)

	def test_summary_failure_does_not_stop_flip(self):
		def broken(*args, **kwargs):
			raise ValueError("no summary")

		with (
			patch.object(build_summary, "record", broken),
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
		):
			version = self.started().building_version
			row = self.run_to_flip()
		self.assertEqual(row.build_version, version)
		self.assertIsNone(_summary(self.company, version))
		# M2, N3: no row, no evidence, and an alert of its own kind says so (a select alert cannot hide it)
		failed = self.alerts(alert, "open_selector_summary_failed")
		self.assertEqual(len(failed), 1)
		self.assertEqual(self.alerts(alert, "open_selector_failed"), [])
		self.assertIn("summary failed class=ValueError phase=summary", failed[0].args[2])
		self.assertRegex(failed[0].args[2], metrics._MESSAGE)

	def test_summary_failure_alert_has_errno(self):
		def broken(*args, **kwargs):
			raise frappe.db.ProgrammingError(1146, f"Table 'tab{self.company}' doesn't exist")

		with (
			patch.object(build_summary, "record", broken),
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
		):
			self.started()
			self.run_to_flip()
		failed = self.alerts(alert, "open_selector_summary_failed")
		self.assertIn("class=ProgrammingError errno=1146 phase=summary", failed[0].args[2])
		self.assertNotIn(self.company, failed[0].args[2])

	def test_summary_timeout_propagates(self):
		def late(*args, **kwargs):
			raise TimeoutError

		with patch.object(build_summary, "record", late):
			version = self.started().building_version
			self.run_full()
			with self.assertRaises(TimeoutError):
				for _ in range(5):
					rebuild.run_rebuild_slice(self.company, version)
		self.assertEqual(_state_row(self.company).build_version, 0)  # the flip did not commit

	def test_verdict_order(self):
		def select(**fields):
			return {"select": {"mode": "shadow", "done": True, **fields}}

		cases = (
			("no_select", {}, 0),
			("clean", select(), 0),
			("incomplete", select(effective="off"), 0),
			("incomplete", select(deferred_overflow=True), 0),
			("incomplete", {"select": {"mode": "shadow", "done": False}}, 0),  # the selector never finished
			("incomplete", {"select": {"mode": "shadow", "done": False, "error": "ValueError"}}, 4),
			(
				"incomplete",
				select(effective="off", error="ValueError"),
				5,
			),  # incomplete before miss and failed
			("miss", select(), 1),
			("miss", select(miss_overflow=3), 0),
			("miss", select(outlier_diff=2), 0),
			("miss", select(error="DeadResume", outlier_diff=2), 0),  # a miss outranks the missing evidence
			("no_evidence", select(error="DeadResume"), 0),
			("no_evidence", select(error="Budget"), 0),
			("failed", select(mark_error="ValueError"), 0),
			("failed", select(mark_error="ValueError"), 3),  # miss rows that were not marked prove no miss
			("miss", select(mark_error="ValueError", outlier_diff=1), 0),  # an outlier difference is no mark
			("miss", select(mark_error="ValueError", miss_overflow=2), 0),
			("no_evidence", {**select(), "c2": {"error": "DeadResume"}}, 0),
			("unsupported", select(error="NullRowsOver"), 0),
			("failed", select(error="ValueError"), 0),
			("failed", select(compare_error="ValueError"), 0),
			("failed", {**select(), "c2": {"error": "ValueError"}}, 0),
			("no_evidence", {**select(error="DeadResume"), "c2": {"error": "DeadResume"}}, 0),
			(
				"no_evidence",
				{**select(error="DeadResume"), "c2": {"error": "ValueError"}},
				0,
			),  # Design 11 order
			(
				"failed",
				{**select(compare_error="ValueError"), "c2": {"error": "DeadResume"}},
				0,
			),  # a failure first
		)
		for expected, checkpoint, misses in cases:
			with self.subTest(expected=expected, checkpoint=checkpoint, misses=misses):
				self.assertEqual(build_summary.verdict(checkpoint, misses), expected)

	def test_forwarded_alert_is_title_only(self):
		missed, _ = self.party_invoice()
		self.age(missed)
		self.flip_with(missed)
		title = metrics.error_title("open_selector_miss")
		rows = [row for row in api_errors.collect_error_log(self.since)["rows"] if row["route"] == title]
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual(row["message"], title)
		for field in ("message", "route"):
			self.assertNotRegex(row[field], r"\d", field)
			self.assertNotIn(self.company, row[field])
			self.assertNotIn(missed.name, row[field])


class OpenOnlyBase(RebuildBase):
	"""The helpers of the open-only cases: the key is a patched attribute (`self.key`) and a summary row is one call.

	The key is read through `switches.open_selector_mode`: a test changes it between units (a callable is called, so
	that a test can put the real reader back). `on` is the default of a build; a company is held only by a Build Summary
	row that `summary_row` writes (the hold read is `open_selector.hold_reason`).
	"""

	selector_default = None  # the open-only cases patch the reader of the key itself

	def setUp(self) -> None:
		super().setUp()
		self.key = "on"
		self.enterContext(
			patch.object(
				switches,
				"open_selector_mode",
				side_effect=lambda: self.key() if callable(self.key) else self.key,
			)
		)
		self.addCleanup(switches.consume_chain_stopped, self.company, "index")
		switches.consume_chain_stopped(self.company, "index")

	# --- helpers --------------------------------------------------------------------------------------

	def summary_row(
		self, company=None, phase2_ms=0, *, verdict="clean", mode="shadow", counters=None, mode_frozen=None
	) -> int:
		"""One Build Summary row of the current selector version (a shadow `clean` one by default).

		The rows of a test are one second apart, in the order they were written (the hold read takes the newest), and
		their build numbers come from one counter: the same test writes the same rows every run. Return the build number.
		"""
		company = company or self.company
		number = next(_SUMMARY_ROWS)
		build = 10**9 + number  # no real build has this number
		frappe.get_doc(
			{
				"doctype": DOCTYPE_BUILD_SUMMARY,
				"name": build_summary.summary_name(company, build),
				"company": company,
				"build_version": build,
				"selector_version": SELECTOR_VERSION,
				"flipped_at": now_datetime() - timedelta(days=1) + timedelta(seconds=number),
				"mode_frozen": mode_frozen or mode,
				"mode_effective": mode,
				"verdict": verdict,
				"counters": json.dumps(
					{"produced": 10, "late": 0, "deferred": 0, "phase2_ms": phase2_ms, **(counters or {})}
				),
				"sample": "[]",
			}
		).db_insert()
		frappe.db.commit()
		return build

	def drop_candidate(self, version: int, *, last: bool = False) -> None:
		"""Delete one candidate row of the building build (committed)."""
		keys = sorted(self.candidate_keys(version))
		kind, no = keys[-1] if last else keys[0]
		frappe.db.sql(
			f"DELETE FROM `{CANDIDATE_TABLE}` WHERE company = %s AND build_version = %s "
			"AND voucher_type = %s AND voucher_no = %s",
			(self.company, version, kind, no),
		)
		frappe.db.commit()

	def bump_version(self) -> int:
		"""The selector version moves by one in every module that holds the name (a release during the build)."""
		new = SELECTOR_VERSION + 1
		for module in (rebuild, open_selector, build_summary):
			self.enterContext(patch.object(module, "SELECTOR_VERSION", new))
		return new

	def started_on(self, company=None) -> int:
		"""A first fill with the key `on` (the default of a build); return the building version."""
		return self.started(company).building_version

	def walk(self, limit=4, scan=40) -> None:
		"""The walk path in tiny pages (the company path off)."""
		for target, name, value in (
			(open_selector, "SELECT_COMPANY_READ_MAX", 3),
			(open_selector, "SELECT_PAGE_ROWS", limit),
			(open_selector, "SELECT_SCAN_ROWS", scan),
			(rebuild, "SELECT_PAGE_MIN", 1),
			(rebuild, "SELECT_PAGE_MAX", 50),
			(rebuild, "SELECT_SCAN_MIN", 1),
			(rebuild, "SELECT_SCAN_MAX", 1000),
		):
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)

	def checkpoint(self) -> dict:
		return _state_row(self.company).rebuild_checkpoint

	def select(self) -> dict:
		return self.checkpoint()["select"]

	def edit(self, mutate) -> None:
		checkpoint = json.loads(json.dumps(self.checkpoint()))
		mutate(checkpoint)
		_sql_set(self.company, rebuild_checkpoint=json.dumps(checkpoint))

	def candidate_keys(self, version: int) -> set:
		frappe.db.rollback()
		rows = frappe.db.sql(
			f"SELECT voucher_type, voucher_no FROM `{CANDIDATE_TABLE}` WHERE company = %s AND build_version = %s "
			"AND reason NOT IN ('miss', 'late', 'deferred')",
			(self.company, version),
		)
		return {tuple(row) for row in rows}

	def reasons(self, version: int, *names) -> int:
		frappe.db.rollback()
		return frappe.db.sql(
			f"SELECT COUNT(*) FROM `{CANDIDATE_TABLE}` WHERE company = %s AND build_version = %s "
			"AND reason IN %s",
			(self.company, version, names),
		)[0][0]

	def off_signature(self) -> list:
		"""The rows of a full rebuild with the selector `off`; the company is wiped again."""
		key, self.key = self.key, "off"
		version = self.started().building_version
		self.run_full()
		signature = _signature(self.company, version)
		_wipe(self.company)
		self.key = key
		return signature

	def recorded_batches(self):
		"""(the list that gets the closure batch of every chunk, a patch that records it)."""
		batches, real = [], voucher_build.closure

		def spy(company, build_version, keys):
			closure = real(company, build_version, keys)
			batches.append(list(closure.batch))
			return closure

		return batches, patch.object(voucher_build, "closure", spy)

	def finish(self, version: int) -> list:
		"""Run to the replay, read the rows THERE, then flip; return the rows.

		The replay rebuilds what changed in the last hours (the overlap), which in a test is every fixture voucher: rows
		that are read after the flip would hide a voucher that the build itself left out.
		"""
		if self.phase() != "replay":
			self.run_full()
		rows = _signature(self.company, version)
		self.run_to_flip()
		return rows

	def run_open_units(self, units: int = 1) -> state.IndexState:
		"""Unit-sized slices until the open pass has run `units` units."""
		self.run_until("invoices")
		for _ in range(400):
			row = _state_row(self.company)
			if (row.rebuild_checkpoint.get("select") or {}).get("open_units", 0) >= units:
				return row
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.fail("the open pass did not run")

	def one_select_unit(self) -> None:
		"""Exactly one select unit of a started build (the walk path leaves the selector unfinished)."""
		self.run_until("invoices")
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.assertFalse(self.select()["done"])

	def kill_chain(self) -> None:
		_sql_set(
			self.company, building_heartbeat=now_datetime() - timedelta(seconds=2 * REBUILD_SLICE_S + 60)
		)

	def alerts(self, spy, kind: str) -> list:
		return [call for call in spy.call_args_list if call.args[0] == kind]

	def error_lines(self, logger) -> str:
		return " ".join(str(call) for call in logger.return_value.error.call_args_list)

	def fallback_lines(self, logger, reason: str) -> list:
		"""The ERROR calls that say the open pass did not run for `reason` (the format and its arguments)."""
		return [
			call
			for call in logger.return_value.error.call_args_list
			if "open_fallback" in call.args[0] and call.args[1] == reason
		]


class OpenOnlyCase(OpenOnlyBase):
	"""The open-only merged phase 2, mode `on` (Design 12, 13)."""

	prefix_tag = "openonly"

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		si1 = fx.invoice(amount=100, terms=2)
		fx.payment_entry(si1, amount=25, term=f"{fx.prefix}-Term-1")
		cls.paid = fx.invoice(amount=100, terms=0)  # closed: the full-pass builds it, the open pass does not
		fx.payment_entry(cls.paid, amount=100)
		si2 = fx.invoice(terms=0, posting_date=add_days(fx.today, -30))
		fx.credit_note(si2, amount=20)
		fx.invoice(terms=0, due_date=add_days(fx.today, 600))  # an outlier term, open: the canary compares it
		fx.invoice(side="Payable", terms=2)
		fx.advance()
		fx.journal_entry()
		fx.payment_entry(side="Receivable", amount=40)

	# --- the open pass --------------------------------------------------------------------------------

	def test_open_only_builds_only_candidates(self):
		expected = self.off_signature()
		full, spy = self.recorded_batches()
		with spy:
			self.key = "off"
			self.started()
			self.run_full()
		_wipe(self.company)
		self.key = "on"
		opened, spy = self.recorded_batches()
		version = self.started_on()
		with spy:
			self.run_full()
		built = {key for batch in opened for key in batch}
		everything = {key for batch in full for key in batch}
		self.assertTrue(built)
		self.assertLess(built, everything)  # a strict subset: the closed invoice is not read
		self.assertNotIn((SI, self.paid.name), built)
		self.assertLessEqual(built, self.candidate_keys(version))
		self.assertEqual(_signature(self.company, version), expected)

	def test_open_only_skips_others_phase(self):
		version = self.started_on()
		with patch.object(rebuild_reads, "other_vouchers", side_effect=AssertionError("others ran")):
			row = self.run_full()
		self.assertEqual(row.rebuild_checkpoint["phase"], "replay")
		self.assertNotIn("others", row.rebuild_checkpoint["phase_ms"])
		self.assertEqual(row.rebuild_checkpoint["select"]["mode"], "on")
		self.assertGreater(_count(CANDIDATE_TABLE, self.company, version), 0)

	def test_open_only_rows_equal_full(self):
		"""The SAME company: mode `off` first (in memory), then mode `on`; both paths of the selector."""
		expected = self.off_signature()
		for path in ("company", "walk"):
			with self.subTest(path=path):
				_wipe(self.company)
				if path == "walk":
					self.walk()
				version = self.started_on()
				rows = self.finish(version)
				self.assertEqual(rows, expected)
				summary = _summary(self.company, version)
				self.assertEqual((summary["verdict"], summary["mode_effective"]), ("clean", "on"))
				self.assertEqual(summary["counters"]["path"], path)
				self.assertGreaterEqual(summary["counters"]["open_units"], 1)
				self.assertEqual(summary["counters"]["open_fallback"], "")

	def test_progress_total_is_candidates(self):
		version = self.started_on()
		row = self.run_open_units(1)
		checkpoint = row.rebuild_checkpoint
		self.assertIn("open", checkpoint["cursor"])
		self.assertEqual(checkpoint["total"], open_selector.count(self.company, version))
		progress = rebuild.progress(row)
		self.assertEqual((progress["phase"], progress["total"]), ("invoices", checkpoint["total"]))
		self.assertTrue(0 < progress["done"] <= progress["total"])

	def test_progress_capped_in_open_pass(self):
		"""a voucher that a closure adds twice would show over 100%."""
		self.started_on()
		row = self.run_open_units(1)
		self.edit(lambda checkpoint: checkpoint.update(done=checkpoint["total"] + 40))
		row = _state_row(self.company)
		progress = rebuild.progress(row)
		self.assertEqual(progress["done"], progress["total"])

	def test_carry_drained_before_replay(self):
		"""A chunk that the closure left over is built before the phase ends: the table is empty, the carry is not."""
		expected = self.off_signature()
		version = self.started_on()
		seen = []
		with (
			patch.object(voucher_build, "VOUCHERS_PER_TXN", 4),
			patch.object(rebuild, "VOUCHERS_PER_TXN", 6),
		):
			self.run_until("invoices")
			for _ in range(400):
				checkpoint = self.checkpoint()
				seen.append((checkpoint["phase"], bool(checkpoint["carry"])))
				if checkpoint["phase"] == "replay":
					break
				self.assertEqual(self.slice_once(), rebuild.CONTINUE)
			else:
				self.fail("the open pass did not end")
		self.assertIn(("invoices", True), seen)  # the carry was used
		self.assertNotIn(("replay", True), seen)
		rows = self.finish(version)
		self.assertEqual(rows, expected)

	def test_maintenance_stop_in_open_pass(self):
		expected = self.off_signature()
		version = self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
			units = self.select()["open_units"]
			with patch.object(switches, "maintenance_on", return_value=True):
				outcome = rebuild.run_rebuild_slice(
					self.company, version, slice_seq=rebuild._slice_seq(_state_row(self.company))
				)
			self.assertEqual(outcome, rebuild.STOPPED)
			self.assertEqual(self.select()["open_units"], units + 1)  # the unit in hand committed
			self.assertEqual(self.checkpoint().get("stopped"), 1)
			rows = self.finish(version)
		self.assertEqual(rows, expected)

	def test_empty_candidate_table_ends_the_pass(self):
		"""No candidate: the pass ends at once and the build flips with no row."""
		version = self.started_on()
		with patch.object(open_selector, "store", return_value=0):
			row = self.run_full()  # the replay would build what changed in the last hours: look before it
		self.assertEqual(_count(ITEM_TABLE, self.company, version), 0)
		self.assertEqual(row.rebuild_checkpoint["total"], 0)
		self.run_to_flip()
		self.assertEqual(_summary(self.company, version)["mode_effective"], "on")

	# --- the entry rule ------------------------------------------------------------------------

	def test_open_pass_predicate_after_each_select_error(self):
		"""Every select error, at any depth, goes to the full pass: rows equal `off`, `open_fallback == error`."""
		self.walk()
		expected = self.off_signature()
		real_unit = open_selector.select_unit

		def stuck(company, cursor):
			unit = real_unit(company, cursor)
			return replace(unit, cursor={**cursor, "done": False})

		def dead(version):
			self.one_select_unit()
			self.kill_chain()
			self.assertTrue(rebuild.resume_if_dead(self.company))

		def raising(error):
			return patch.object(open_selector, "select_unit", side_effect=error)

		cases = (
			("DeadResume", "no_evidence", None, dead),
			("Budget", "no_evidence", patch.object(rebuild, "_over_budget", return_value=True), None),
			("NoProgress", "failed", None, "stuck"),
			("NullRowsOver", "unsupported", raising(open_selector.NullRowsOver), None),
			("CompanyReadTimeout", "failed", raising(open_selector.CompanyReadTimeout), None),
			("OperationalError", "failed", raising(frappe.db.OperationalError(1054, "unknown")), None),
		)
		for error, verdict, patcher, step in cases:
			with self.subTest(error=error):
				_wipe(self.company)
				version = self.started_on()
				if step == "stuck":
					self.one_select_unit()
					patcher = patch.object(open_selector, "select_unit", stuck)
				elif step:
					step(version)
				with patcher or patch.object(rebuild, "_clock", rebuild._clock):
					rows = self.finish(version)
				self.assertEqual(rows, expected)
				summary = _summary(self.company, version)
				self.assertEqual(summary["verdict"], verdict)
				self.assertEqual(summary["counters"]["open_fallback"], "error")
				self.assertEqual(summary["counters"]["open_units"], 0)
				self.assertEqual(summary["counters"]["select_error"], error)

	def test_persist_failure_in_select_falls_back_to_full_pass(self):
		"""A select unit that fails the whole slice: `_persist_failure` sets `select.error`; the retried build is full."""
		self.walk()
		expected = self.off_signature()
		version = self.started_on()
		self.one_select_unit()

		def conflict(*args, **kwargs):
			raise writer.WriteConflict("lost")

		with patch.object(open_selector, "select_unit", conflict):
			self.assertEqual(self.slice_once(), rebuild.FAILED)
		self.assertEqual(self.select()["error"], "WriteConflict")
		rows = self.finish(version)
		self.assertEqual(rows, expected)
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "failed")
		self.assertEqual(summary["counters"]["open_fallback"], "error")

	def test_selector_failure_falls_back_to_full_pass(self):
		expected = self.off_signature()
		version = self.started_on()

		def broken(*args, **kwargs):
			raise ValueError("broken")

		with patch.object(open_selector, "select_unit", broken):
			row = self.run_full()
		select = row.rebuild_checkpoint["select"]
		self.assertEqual(
			(select["done"], select["error"], select["open_fallback"]), (True, "ValueError", "error")
		)
		self.assertIn("others", row.rebuild_checkpoint["phase_ms"])  # the full pass ran, `others` included
		self.assertEqual(_signature(self.company, version), expected)

	def test_off_during_select_in_mode_on_runs_full_pass(self):
		self.walk()
		expected = self.off_signature()
		version = self.started_on()
		self.one_select_unit()
		self.key = "off"
		rows = self.finish(version)
		self.assertEqual(rows, expected)
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "incomplete")
		self.assertEqual((summary["mode_frozen"], summary["mode_effective"]), ("on", "off"))
		self.assertEqual(summary["counters"]["open_fallback"], "config")
		self.assertEqual(summary["counters"]["open_units"], 0)

	def test_shadow_during_select_in_mode_on_runs_shadow_compare(self):
		self.walk()
		expected = self.off_signature()
		version = self.started_on()
		self.one_select_unit()
		self.key = "shadow"
		rows = self.finish(version)
		self.assertEqual(rows, expected)
		summary = _summary(self.company, version)
		self.assertEqual((summary["mode_frozen"], summary["mode_effective"]), ("on", "shadow"))
		self.assertEqual(summary["verdict"], "clean")  # valid shadow evidence: the compare ran on a full pass
		self.assertGreater(summary["counters"]["produced"], 0)
		self.assertEqual(summary["counters"]["open_fallback"], "config")

	def test_downgrade_mid_pass_runs_full_and_sticks(self):
		expected = self.off_signature()
		version = self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
			self.assertIn("open", self.checkpoint()["cursor"])
			self.key = "shadow"
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
			checkpoint = self.checkpoint()
			self.assertIn("side", checkpoint["cursor"])
			self.assertNotIn("open", checkpoint["cursor"])
			self.assertEqual(checkpoint["total"], rebuild_reads.invoice_count(self.company))
			self.assertEqual(checkpoint["select"]["open_fallback"], "config")
			self.assertEqual(checkpoint["select"]["effective"], "shadow")
			units = checkpoint["select"]["open_units"]
			self.key = "on"  # an upgrade never applies to a running build
			rows = self.finish(version)
		self.assertEqual(rows, expected)
		summary = _summary(self.company, version)
		self.assertEqual((summary["verdict"], summary["mode_effective"]), ("clean", "shadow"))
		self.assertEqual(summary["counters"]["open_units"], units)  # the open pass never resumed

	def test_shadow_mid_open_pass_restarts_full_with_compare(self):
		version = self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
			self.key = "shadow"
			with patch.object(rebuild, "_shadow_missing", wraps=rebuild._shadow_missing) as missing:
				self.run_to_flip()
		self.assertTrue(missing.called)  # the miss compare runs on the restarted full pass
		summary = _summary(self.company, version)
		self.assertEqual((summary["verdict"], summary["mode_effective"]), ("clean", "shadow"))
		self.assertEqual(summary["counters"]["misses"], 0)

	def test_mode_read_error_keeps_open_pass(self):
		expected = self.off_signature()
		version = self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
			self.key = None  # the key cannot be read: the frozen mode stays
			rows = self.finish(version)
		self.assertEqual(rows, expected)
		summary = _summary(self.company, version)
		self.assertEqual((summary["verdict"], summary["mode_effective"]), ("clean", "on"))
		self.assertEqual(summary["counters"]["open_fallback"], "")
		self.assertGreater(summary["counters"]["open_units"], 1)

	def test_open_fallback_is_not_path_fallback(self):
		"""`fallback` says why the walk was taken; `open_fallback` says why the open pass did not run."""
		self.walk()
		self.started_on()
		with patch.object(open_selector, "walk_after_dead_company", return_value=True):
			self.run_until("invoices")
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.key = "shadow"
		version = _state_row(self.company).building_version
		self.run_to_flip()
		counters = _summary(self.company, version)["counters"]
		self.assertEqual(counters["fallback"], open_selector.FALLBACK_DEAD_COMPANY)
		self.assertEqual(counters["open_fallback"], "config")

	def test_r1_guard_resets_open_cursor(self):
		"""An open cursor that the entry rule does not allow, and a shape this code does not know: the full pass."""
		expected = self.off_signature()
		for label, cursor, key, error in (
			("open cursor, select error", {"open": {"type": "", "no": ""}}, "on", "ValueError"),
			("open cursor, key off", {"open": {"type": "", "no": ""}}, "off", None),
			("unknown shape", {"later": 1}, "off", None),
		):
			with self.subTest(label):
				_wipe(self.company)
				self.key = "on"
				version = self.started_on()
				self.run_until("invoices")
				if error:
					self.edit(lambda c, error=error: c["select"].update(done=True, error=error))
				self.edit(
					lambda c, cursor=cursor: c.update(cursor=cursor, carry=[[SI, "X"]], done=5, total=99)
				)
				self.key = key
				self.assertEqual(self.slice_once(), rebuild.CONTINUE)
				checkpoint = self.checkpoint()
				self.assertEqual(
					(set(checkpoint["cursor"]), checkpoint["total"]),
					({"side", "after"}, rebuild_reads.invoice_count(self.company)),
				)
				self.assertNotIn([SI, "X"], checkpoint["carry"])
				rows = self.finish(version)
				self.assertEqual(rows, expected)

	# --- the hold at the start --------------------------------------------------------------

	def test_default_build_runs_open_pass(self):
		"""No key, no Build Summary row: the build freezes `on`, runs the open pass and its rows equal `off`."""
		expected = self.off_signature()
		self.key = _REAL_MODE
		with patch.object(frappe, "get_site_config", return_value={}):
			version = self.started().building_version
			self.assertEqual(self.select()["mode"], "on")
			self.assertNotIn("held_by", self.select())
			rows = self.finish(version)
		self.assertEqual(rows, expected)
		summary = _summary(self.company, version)
		self.assertEqual((summary["verdict"], summary["mode_effective"]), ("clean", "on"))
		self.assertGreaterEqual(summary["counters"]["open_units"], 1)
		self.assertEqual((summary["counters"]["open_fallback"], summary["counters"]["held_by"]), ("", ""))

	def held_build(self, reason: str, **row) -> int:
		"""A company that has a sign of a miss (a Build Summary row) starts a build; return its version."""
		self.summary_row(**row)
		version = self.started().building_version
		self.assertEqual((self.select()["mode"], self.select()["held_by"]), ("shadow", reason))
		return version

	def test_hold_after_reconcile_miss_runs_shadow(self):
		expected = self.off_signature()
		version = self.held_build("reconcile_miss", mode="reconcile", verdict="miss", mode_frozen="on")
		rows = self.finish(version)
		self.assertEqual(rows, expected)  # the check build is a full pass
		summary = _summary(self.company, version)
		self.assertEqual((summary["verdict"], summary["mode_effective"]), ("clean", "shadow"))
		self.assertEqual(summary["counters"]["open_units"], 0)
		self.assertEqual(summary["counters"]["held_by"], "reconcile_miss")

	def test_hold_after_canary_miss_runs_shadow(self):
		version = self.held_build("canary_miss", mode="on", verdict="miss")
		self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertEqual(
			(summary["mode_effective"], summary["counters"]["held_by"]), ("shadow", "canary_miss")
		)
		self.assertGreater(summary["counters"]["produced"], 0)  # the miss compare ran

	def test_held_shadow_clean_returns_to_on(self):
		expected = self.off_signature()
		version = self.held_build("reconcile_miss", mode="reconcile", verdict="miss", mode_frozen="on")
		self.run_to_flip()
		self.assertEqual(_summary(self.company, version)["verdict"], "clean")  # the newest row of the company
		version = self.started(reason="periodic").building_version
		self.assertEqual(self.select()["mode"], "on")
		self.assertNotIn("held_by", self.select())
		self.assertEqual(self.finish(version), expected)
		self.assertGreaterEqual(_summary(self.company, version)["counters"]["open_units"], 1)

	def test_held_shadow_miss_stays_held(self):
		"""A check build that reproduces the miss is the newest row: the next build is held again."""

		def diff(company, build_version, since, found, result):
			rebuild._bump(found, outlier_diff=1)

		version = self.held_build("canary_miss", mode="on", verdict="miss")
		with patch.object(rebuild, "_shadow_outliers", diff):
			self.run_to_flip()
		self.assertEqual(_summary(self.company, version)["verdict"], "miss")
		fields = rebuild._selector_fields(self.company)["select"]
		self.assertEqual((fields["mode"], fields["held_by"]), ("shadow", "shadow_miss"))

	def test_hold_cleared_by_selector_version_bump(self):
		self.summary_row(mode="reconcile", verdict="miss", mode_frozen="on")
		self.assertEqual(rebuild._selector_fields(self.company)["select"]["mode"], "shadow")
		new = self.bump_version()
		fields = rebuild._selector_fields(self.company)["select"]
		self.assertEqual((fields["mode"], fields["version"]), ("on", new))
		self.assertNotIn("held_by", fields)

	def test_hold_read_error_runs_on_and_alerts(self):
		"""The hold read fails: the build runs `on`; one ERROR line and one alert, with the class only."""
		secret = f"{self.fx.prefix}-SECRET"
		expected = self.off_signature()
		with (
			patch.object(open_selector, "hold_reason", side_effect=ValueError(f"cannot read {secret}")),
			patch.object(frappe, "logger") as logger,
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
		):
			version = self.started().building_version
		self.assertEqual(self.select()["mode"], "on")
		self.assertIn("hold_read_failed", self.error_lines(logger))
		self.assertIn("ValueError", self.error_lines(logger))
		self.assertEqual(
			self.alerts(alert, "open_selector_failed"), []
		)  # its own kind: mode_unknown cannot hide it
		sent = self.alerts(alert, "open_selector_hold_read_failed")
		self.assertEqual(len(sent), 1)
		self.assertIn("class=ValueError", sent[0].args[2])
		self.assertRegex(sent[0].args[2], metrics._MESSAGE)
		self.assertNotIn(secret, " ".join(str(call) for call in logger.mock_calls + alert.mock_calls))
		self.assertEqual(self.finish(version), expected)
		self.assertGreaterEqual(_summary(self.company, version)["counters"]["open_units"], 1)

	def test_start_writes_the_alerts_it_queued(self):
		"""`start_rebuild` runs from `bench execute` too, and no job flushes there: the alerts of the start are written."""
		for name, kind, patches in (
			(
				"hold_read_failed",
				"open_selector_hold_read_failed",
				patch.object(open_selector, "hold_reason", side_effect=ValueError("x")),
			),
			(
				"mode_unknown",
				"open_selector_failed",
				patch.object(switches, "open_selector_mode", return_value=None),
			),
		):
			with self.subTest(alert=name):
				_wipe(self.company)
				with patches, patch.object(metrics, "_write") as write:
					self.started()
				self.assertEqual([call.args[0] for call in write.call_args_list], [kind])
				self.assertIn(name, write.call_args.args[2])
				self.assertEqual(metrics._queue(), {})

	def test_select_error_is_not_a_hold(self):
		"""A select error runs the full pass for THIS build; the next build is `on` again (no hold)."""
		self.walk()
		expected = self.off_signature()
		real_unit = open_selector.select_unit

		def dead():
			self.one_select_unit()
			self.kill_chain()
			self.assertTrue(rebuild.resume_if_dead(self.company))

		def lose(version):
			self.run_past_select()
			self.drop_candidate(version)

		cases = (
			("Budget", "no_evidence", patch.object(rebuild, "_over_budget", return_value=True), None),
			("DeadResume", "no_evidence", None, lambda version: dead()),
			(
				"NullRowsOver",
				"unsupported",
				patch.object(open_selector, "select_unit", side_effect=open_selector.NullRowsOver),
				None,
			),
			("CandidateLoss", "failed", None, lose),
		)
		for error, verdict, patcher, step in cases:
			with self.subTest(error=error):
				_wipe(self.company)
				version = self.started().building_version
				if step:
					step(version)
				with patcher or patch.object(open_selector, "select_unit", real_unit):
					rows = self.finish(version)
				self.assertEqual(rows, expected)
				summary = _summary(self.company, version)
				self.assertEqual(
					(summary["verdict"], summary["counters"]["open_fallback"]), (verdict, "error")
				)
				self.assertEqual(summary["counters"]["select_error"], error)
				self.assertEqual(summary["counters"]["held_by"], "")
				self.assertEqual(rebuild._selector_fields(self.company)["select"]["mode"], "on")
				self.assertEqual(self.started(reason="periodic").building_version > 0, True)

	# --- the canary and the counters ---------------------------------------------------

	def test_on_writes_no_miss_rows_and_canary_runs(self):
		hidden = self.fx.invoice(terms=0)
		frappe.db.commit()
		real = open_selector.store

		def store(company, build_version, candidates):
			return real(
				company, build_version, {k: v for k, v in candidates.items() if k != (SI, hidden.name)}
			)

		version = self.started_on()
		with (
			patch.object(open_selector, "store", store),
			patch.object(rebuild, "_shadow_outliers", wraps=rebuild._shadow_outliers) as canary,
			patch.object(rebuild, "_shadow_missing", wraps=rebuild._shadow_missing) as missing,
		):
			self.run_to_flip()
		self.assertTrue(canary.called)
		missing.assert_not_called()
		self.assertEqual(self.reasons(version, "miss", "late", "deferred"), 0)
		counters = _summary(self.company, version)["counters"]
		self.assertEqual((counters["produced"], counters["missing"], counters["misses"]), (0, 0, 0))

	def test_outlier_canary_runs_in_mode_on(self):
		version = self.started_on()
		with patch.object(rebuild, "_shadow_outliers", wraps=rebuild._shadow_outliers) as canary:
			self.run_to_flip()
		self.assertTrue(canary.called)
		summary = _summary(self.company, version)
		self.assertEqual((summary["verdict"], summary["mode_effective"]), ("clean", "on"))
		self.assertEqual(summary["counters"]["outlier_diff"], 0)
		self.assertGreaterEqual(summary["counters"]["open_units"], 1)  # the canary ran on open-pass chunks

	def test_canary_diff_is_a_miss_with_canary_prefix(self):
		def diff(company, build_version, since, found, result):
			rebuild._bump(found, outlier_diff=1)

		with (
			patch.object(rebuild, "_shadow_outliers", diff),
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as alert,
		):
			version = self.started_on()
			self.run_to_flip()
		summary = _summary(self.company, version)
		self.assertEqual((summary["verdict"], summary["mode_effective"]), ("miss", "on"))
		self.assertEqual(self.alerts(alert, "open_selector_miss"), [])  # its own kind: no shadow runbook
		sent = self.alerts(alert, "open_selector_canary_miss")
		self.assertEqual(len(sent), 1)
		self.assertTrue(sent[0].args[2].startswith("canary_miss "), sent[0].args[2])
		self.assertRegex(sent[0].args[2], metrics._MESSAGE)

	def test_canary_error_ends_canary_not_open_pass(self):
		expected = self.off_signature()

		def broken(*args, **kwargs):
			raise ValueError("canary")

		version = self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2), patch.object(rebuild, "_shadow_outliers", broken):
			rows = self.finish(version)
		self.assertEqual(rows, expected)
		summary = _summary(self.company, version)
		self.assertEqual((summary["verdict"], summary["mode_effective"]), ("failed", "on"))
		self.assertEqual(summary["counters"]["compare_error"], "ValueError")
		self.assertGreater(
			summary["counters"]["open_units"], 1
		)  # the open pass went on after the canary ended
		self.assertEqual(summary["counters"]["open_fallback"], "")

	def test_open_pass_time_in_phase2_ms(self):
		version = self.started_on()
		row = self.run_full()
		phase_ms = row.rebuild_checkpoint["phase_ms"]
		self.assertGreater(phase_ms["invoices"], 0)
		self.assertEqual(
			set(phase_ms), {"hist", "outliers", "select", "invoices"}
		)  # no `open` label, no `others`
		self.run_to_flip()
		self.assertEqual(_summary(self.company, version)["counters"]["phase2_ms"], phase_ms["invoices"])

	def test_open_built_counter(self):
		clock = _Clock()

		def stepping():
			return clock.step(0.25)

		batches, spy = self.recorded_batches()
		version = self.started_on()
		with patch.object(rebuild, "_clock", stepping):
			with spy:  # the phases of the build, not the replay (it builds what changed in the last hours)
				self.run_full()
			self.run_to_flip()
		counters = _summary(self.company, version)["counters"]
		total = sum(len(batch) for batch in batches)
		self.assertGreater(total, 0)
		self.assertEqual((counters["open_built"], counters["built"]), (total, total))
		self.assertGreaterEqual(counters["open_units"], 1)
		self.assertEqual(counters["open_unit_max_ms"], 250)  # one step between the two reads of a unit

	def test_open_unit_page_follows_the_unit_target(self):
		"""A unit that takes longer than the target gets a smaller page next; no voucher is skipped or built twice."""
		expected = self.off_signature()
		clock = _Clock()
		per_voucher_ms = 600  # a page of 8 vouchers is 4,800 ms: over the target of 3,000 ms
		real_build, sizes, batches = voucher_build.build, [], []

		def slow_build(company, build_version, batch, window):
			batches.append(list(batch))
			clock.step(per_voucher_ms * len(batch) / 1000)
			return real_build(company, build_version, batch, window)

		real_page, paged = open_selector.candidate_page, []

		def page(company, build_version, after, limit):
			sizes.append(limit)
			paged.extend(keys := real_page(company, build_version, after, limit))
			return keys

		version = self.started_on()
		with (
			patch.object(rebuild, "_clock", clock),
			patch.object(rebuild, "OPEN_PAGE_START", 8),
			patch.object(rebuild, "OPEN_PAGE_MIN", 2),
			patch.object(voucher_build, "build", slow_build),
			patch.object(open_selector, "candidate_page", page),
		):
			rows = self.finish(version)
		self.assertEqual(rows, expected)
		self.assertEqual(sizes[0], 8)
		self.assertLess(sizes[1], 8)  # the first unit took over the target: the next page fits it
		self.assertLessEqual(sizes[1] * per_voucher_ms, OPEN_UNIT_TARGET_MS)
		self.assertEqual(sorted(paged), sorted(self.candidate_keys(version)))  # every candidate paged once
		self.assertLessEqual(set(paged), {key for batch in batches for key in batch})  # and built

	def open_page_sizes(self, per_voucher_ms: int, *, start: int, minimum: int) -> list:
		"""The page sizes (the limit of every read of the candidate table) of an open pass whose vouchers take `per_voucher_ms`."""
		clock, sizes = _Clock(), []
		real_build, real_page = voucher_build.build, open_selector.candidate_page

		def slow_build(company, build_version, batch, window):
			clock.step(per_voucher_ms * len(batch) / 1000)
			return real_build(company, build_version, batch, window)

		def page(company, build_version, after, limit):
			sizes.append(limit)
			return real_page(company, build_version, after, limit)

		version = self.started_on()
		with (
			patch.object(rebuild, "_clock", clock),
			patch.object(rebuild, "OPEN_PAGE_START", start),
			patch.object(rebuild, "OPEN_PAGE_MIN", minimum),
			patch.object(voucher_build, "build", slow_build),
			patch.object(open_selector, "candidate_page", page),
		):
			self.finish(version)
		return sizes

	def test_open_page_never_goes_below_the_floor(self):
		"""One voucher takes longer than the whole target: the page is the floor, not zero and not one."""
		sizes = self.open_page_sizes(OPEN_UNIT_TARGET_MS + 1_000, start=4, minimum=2)
		self.assertGreater(len(sizes), 2)
		self.assertEqual(sizes[0], 4)
		self.assertEqual(set(sizes[1:]), {2})

	def test_open_page_at_most_doubles_after_a_fast_unit(self):
		"""A unit that took no time does not jump to the top: the next page is twice this one at most."""
		sizes = self.open_page_sizes(0, start=1, minimum=1)
		self.assertGreater(len(sizes), 2)
		self.assertEqual(sizes[:3], [1, 2, 4])

	def test_built_counts_the_full_pass_too(self):
		"""`built` counts the vouchers of phase 2 in every mode that has a selector, with or without the compare."""
		self.key = "shadow"
		version = self.started().building_version

		def broken(*args, **kwargs):
			raise ValueError("broken")

		with patch.object(open_selector, "select_unit", broken):
			self.run_to_flip()
		counters = _summary(self.company, version)["counters"]
		self.assertGreater(counters["built"], 0)  # the selector failed, so no compare ran
		self.assertEqual(counters["open_built"], 0)

	def test_janitor_mid_open_pass_keeps_building_candidates(self):
		"""the janitor never deletes the candidate rows of the building build."""
		version = self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
		before = _count(CANDIDATE_TABLE, self.company, version)
		self.assertGreater(before, 0)
		rebuild_flip.janitor_company(self.company)
		self.assertEqual(_count(CANDIDATE_TABLE, self.company, version), before)
		self.run_to_flip()

	# --- the version freeze -----------------------------------------------------------------------------

	def test_selector_version_is_frozen_at_start(self):
		self.started_on()
		self.assertEqual(self.select()["version"], SELECTOR_VERSION)

	def test_version_bump_mid_build_runs_full_pass(self):
		self.walk()
		expected = self.off_signature()
		version = self.started_on()
		self.one_select_unit()
		self.bump_version()
		with patch.object(frappe, "logger") as logger:
			rows = self.finish(version)
		self.assertEqual(rows, expected)
		self.assertEqual(len(self.fallback_lines(logger, "version")), 1)
		summary = _summary(self.company, version)
		self.assertEqual(summary["counters"]["open_fallback"], "version")
		self.assertEqual(summary["counters"]["open_units"], 0)
		self.assertEqual(summary["selector_version"], SELECTOR_VERSION)  # the row says what the build froze

	def test_version_bump_during_open_pass_runs_full_pass(self):
		expected = self.off_signature()
		version = self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
			self.bump_version()
			rows = self.finish(version)
		self.assertEqual(rows, expected)
		self.assertEqual(_summary(self.company, version)["counters"]["open_fallback"], "version")

	# --- the scaled budget -------------------------------------------------------------------------

	def test_budget_accepts_on_rows_that_ran_the_full_pass(self):
		"""The phase 2 of an `on` row with an `open_fallback` of `error` or `version` is a full pass."""
		for fallback, scaled in (("error", True), ("version", True), ("config", False), ("", False)):
			with self.subTest(open_fallback=fallback):
				_wipe(self.company)
				self.summary_row(
					mode="on",
					verdict="no_evidence",
					phase2_ms=900 * 60_000,
					counters={"open_fallback": fallback},
				)
				expected = int(SELECT_BUDGET_SHARE * 900 * 60_000) if scaled else SELECT_BUDGET_MS
				self.assertEqual(rebuild._select_budget_ms(self.company), expected)

	# --- a key raised during a build ---------------------------------------------------------------

	def test_key_raised_to_on_during_select_never_applies(self):
		self.walk()
		self.key = "shadow"
		version = self.started().building_version
		self.assertEqual(self.select()["mode"], "shadow")
		self.one_select_unit()
		self.key = "on"
		rows = self.finish(version)
		self.assertTrue(rows)
		summary = _summary(self.company, version)
		self.assertEqual((summary["mode_frozen"], summary["mode_effective"]), ("shadow", "shadow"))
		self.assertEqual(summary["verdict"], "clean")
		self.assertEqual((summary["counters"]["open_units"], summary["counters"]["open_fallback"]), (0, ""))

	# --- the candidates are read with care ---------------------------------------------------------

	def assert_candidate_loss(self, version: int, expected: list, spy) -> None:
		rows = self.finish(version)
		self.assertEqual(rows, expected)  # the full pass built what the table lost
		counters = _summary(self.company, version)["counters"]
		self.assertEqual((counters["select_error"], counters["open_fallback"]), ("CandidateLoss", "error"))
		sent = self.alerts(spy, "open_selector_failed")
		self.assertEqual(len(sent), 1)
		self.assertIn("class=CandidateLoss", sent[0].args[2])
		self.assertRegex(sent[0].args[2], metrics._MESSAGE)
		self.assertEqual(_summary(self.company, version)["verdict"], "failed")

	def test_candidate_loss_before_the_first_open_unit_runs_full_pass(self):
		expected = self.off_signature()
		version = self.started_on()
		self.run_past_select()
		self.drop_candidate(version)
		with patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as spy:
			self.assert_candidate_loss(version, expected, spy)
		self.assertEqual(_summary(self.company, version)["counters"]["open_units"], 0)

	def test_candidate_loss_during_the_pass_runs_full_pass(self):
		"""A row after the cursor vanishes: the table runs out early and its count is not the first one."""
		expected = self.off_signature()
		version = self.started_on()
		with (
			patch.object(rebuild, "VOUCHERS_PER_TXN", 2),
			patch.object(metrics, "queue_alert", wraps=metrics.queue_alert) as spy,
		):
			self.run_open_units(1)
			self.drop_candidate(version, last=True)
			self.assert_candidate_loss(version, expected, spy)
		self.assertGreaterEqual(_summary(self.company, version)["counters"]["open_units"], 1)

	def test_candidate_read_error_runs_full_pass(self):
		"""A read error of the open pass ends the selector like any select error: full pass, class only, alert."""
		expected = self.off_signature()
		for target, error in (
			("candidate_page", frappe.db.OperationalError(1054, "unknown")),
			("count", ValueError("x")),
		):
			with self.subTest(read=target):
				_wipe(self.company)
				version = self.started_on()
				with patch.object(open_selector, target, side_effect=error):
					rows = self.finish(version)
				self.assertEqual(rows, expected)
				counters = _summary(self.company, version)["counters"]
				self.assertEqual(counters["select_error"], type(error).__name__)
				self.assertEqual((counters["open_fallback"], counters["open_units"]), ("error", 0))

	def test_candidate_read_conflict_is_not_swallowed(self):
		"""A rollback-class error (a lost lock, a write conflict) is the caller's: the slice fails and retries."""
		self.started_on()
		self.run_past_select()
		with patch.object(open_selector, "candidate_page", side_effect=writer.WriteConflict("lost")):
			self.assertEqual(self.slice_once(), rebuild.FAILED)
		self.assertNotIn("error", self.select())

	# --- a dead worker in the open pass -----------------------------------------------------------

	def test_first_dead_unit_in_open_pass_goes_on_with_the_open_pass(self):
		"""The open pass allows two dead units: the first one is charged to the pass and the pass resumes."""
		expected = self.off_signature()
		version = self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
			self.kill_chain()
			self.assertTrue(rebuild.resume_if_dead(self.company))
			self.assertEqual(self.select()["open_dead_resumes"], 1)
			self.assertEqual(self.checkpoint().get("resumes", 0), 0)  # charged to the pass, not to RESUME_CAP
			rows = self.finish(version)
		self.assertEqual(rows, expected)
		summary = _summary(self.company, version)
		counters = summary["counters"]
		self.assertEqual((counters["select_error"], counters["open_fallback"]), ("", ""))
		self.assertGreater(counters["open_units"], 1)
		self.assertNotEqual(summary["verdict"], "no_evidence")

	def test_second_dead_unit_in_open_pass_falls_back_to_full_pass(self):
		expected = self.off_signature()
		version = self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
			for _ in range(2):
				self.kill_chain()
				self.assertTrue(rebuild.resume_if_dead(self.company))
			self.assertEqual(self.select()["open_dead_resumes"], 2)
			self.assertEqual(self.checkpoint().get("resumes", 0), 0)
			rows = self.finish(version)
		self.assertEqual(rows, expected)
		summary = _summary(self.company, version)
		self.assertEqual(summary["verdict"], "no_evidence")
		self.assertEqual(
			(summary["counters"]["select_error"], summary["counters"]["open_fallback"]),
			("DeadResume", "error"),
		)

	def test_third_death_in_open_pass_is_a_normal_resume(self):
		self.started_on()
		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2):
			self.run_open_units(1)
		for _ in range(3):
			self.kill_chain()
			self.assertTrue(rebuild.resume_if_dead(self.company))
		self.assertEqual(self.select()["open_dead_resumes"], OPEN_DEAD_RESUMES_MAX)
		self.assertEqual(self.checkpoint()["resumes"], 1)

	def test_dead_first_open_unit_is_charged_too(self):
		"""The cursor is still empty when the first open unit dies: the full pass cannot be told from it by the cursor."""
		self.started_on()
		self.run_past_select()
		self.kill_chain()
		self.assertTrue(rebuild.resume_if_dead(self.company))
		self.assertEqual(self.select()["open_dead_resumes"], 1)

	def test_the_select_and_the_set_based_phase_keep_one_dead_resume(self):
		self.assertEqual((SELECT_DEAD_RESUMES_MAX, C2_DEAD_RESUMES_MAX, OPEN_DEAD_RESUMES_MAX), (1, 1, 2))

	def test_dead_unit_in_full_pass_after_fallback_is_a_normal_resume(self):
		self.started_on()
		self.run_past_select()
		self.edit(lambda c: c["select"].update(error="Budget"))
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)  # the first unit of the full pass
		self.kill_chain()
		self.assertTrue(rebuild.resume_if_dead(self.company))
		self.assertNotIn("open_dead_resumes", self.select())
		self.assertEqual(self.checkpoint()["resumes"], 1)

	# --- the guard and the helpers (D6, m1, m2) ---------------------------------------------------------

	def test_full_cursor_under_the_open_rule_ends_as_a_full_pass(self):
		"""A full-pass cursor with the open rule true (a hand-edited checkpoint) is never turned into the open pass."""
		version = self.started_on()
		self.run_past_select()
		self.edit(lambda c: c.update(cursor={"side": rebuild.SIDES[0], "after": ""}))
		with patch.object(open_selector, "candidate_page", side_effect=AssertionError("open unit")):
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		select = self.select()
		self.assertEqual(select.get("open_units", 0), 0)
		self.assertNotIn(
			"error", select
		)  # no read of the open pass failed: the guard, not the isolation, ended it
		self.assertNotIn("open_fallback", select)
		self.assertEqual(self.checkpoint()["cursor"]["side"], rebuild.SIDES[0])
		self.assertTrue(self.finish(version))

	def test_cursor_shapes(self):
		shape = rebuild._cursor_shape
		self.assertEqual(shape({}), "start")
		self.assertEqual(shape({"side": "Receivable", "after": ""}), "full")
		self.assertEqual(shape({"open": {"type": "", "no": ""}}), "open")
		self.assertEqual(shape({"later": 1}), "unknown")

	def test_next_keys_carry_then_page(self):
		moved = []
		self.assertEqual(
			rebuild._next_keys({"carry": [["a", "1"]]}, lambda: self.fail("read"), moved.append), [["a", "1"]]
		)
		self.assertEqual(moved, [])  # the carry never moves the cursor
		self.assertEqual(rebuild._next_keys({"carry": []}, lambda: [("a", "2")], moved.append), [("a", "2")])
		self.assertEqual(moved, [[("a", "2")]])
		self.assertEqual(rebuild._next_keys({"carry": []}, lambda: [], moved.append), [])
		self.assertEqual(len(moved), 1)  # an empty page moves nothing

	# --- counters -----------------------------------------------------------------------------

	def test_open_ms_counter(self):
		clock = _Clock()
		version = self.started_on()
		with patch.object(rebuild, "_clock", lambda: clock.step(0.25)):
			self.run_to_flip()
		counters = _summary(self.company, version)["counters"]
		self.assertGreaterEqual(counters["open_units"], 1)
		self.assertEqual(counters["open_ms"], 250 * counters["open_units"])

	def test_config_fallback_writes_one_error_line(self):
		self.walk()
		version = self.started_on()
		self.one_select_unit()
		self.key = "shadow"
		with patch.object(frappe, "logger") as logger:
			self.finish(version)
		self.assertEqual(len(self.fallback_lines(logger, "config")), 1)
		self.assertNotIn(self.company, self.error_lines(logger))

	def test_restart_resets_built_and_keeps_the_open_counters(self):
		self.started_on()
		built, real = [], voucher_build.build

		def spy(*args, **kwargs):
			result = real(*args, **kwargs)
			built.append(len(result.voucher_keys))
			return result

		with patch.object(rebuild, "VOUCHERS_PER_TXN", 2), patch.object(voucher_build, "build", spy):
			self.run_open_units(1)
			opened = self.select()["open_built"]
			self.assertEqual(self.select()["built"], opened)
			self.key = "shadow"
			self.assertEqual(self.slice_once(), rebuild.CONTINUE)  # restarts and builds the first full page
		select = self.select()
		self.assertEqual(select["built"], built[-1])
		self.assertEqual(select["open_built"], opened)
		self.assertGreaterEqual(select["open_units"], 1)

	def test_progress_stays_capped_after_the_open_pass(self):
		self.started_on()
		row = self.run_full()
		self.assertEqual(row.rebuild_checkpoint["phase"], "replay")
		self.edit(lambda checkpoint: checkpoint.update(done=checkpoint["total"] + 40))
		progress = rebuild.progress(_state_row(self.company))
		self.assertEqual((progress["phase"], progress["done"]), ("replay", progress["total"]))

	def test_progress_not_capped_after_a_fallback(self):
		self.started_on()
		self.run_open_units(1)
		self.key = "shadow"
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.edit(lambda checkpoint: checkpoint.update(done=checkpoint["total"] + 40))
		progress = rebuild.progress(_state_row(self.company))
		self.assertEqual(progress["done"], progress["total"] + 40)

	# --- the canary read --------------------------------------------------------------------------

	def test_canary_reads_the_outlier_table_by_its_key(self):
		self.started_on()
		queries = []
		real = frappe.db.sql

		def spy(query, *args, **kwargs):
			queries.append(str(query))
			return real(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", spy):
			self.run_to_flip()
		reads = [text for text in queries if f"`{OUTLIER_TABLE}`" in text and "`invoice` IN" in text]
		self.assertTrue(reads)
		self.assertTrue(all("FORCE INDEX (`company_build_invoice`)" in text for text in reads), reads)


class OpenOnlyAllClosedCase(OpenOnlyBase):
	"""A company whose every invoice is paid, with outlier terms: no candidate, and the outlier rows are phase 1b's."""

	prefix_tag = "oclosed"

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		for _ in range(12):
			fx.payment_entry(fx.invoice(terms=0), amount=100)
		for _ in range(2):
			fx.payment_entry(fx.invoice(terms=0, due_date=add_days(fx.today, 600)), amount=100)

	def test_no_candidate_and_the_same_outliers_as_off(self):
		self.assertTrue(_expected_outliers(self.company, "Receivable"))  # the fixture has outlier terms
		self.key = "off"
		off = self.started().building_version
		self.run_to_flip()
		expected = (_signature(self.company, off), _outliers(self.company, off))
		_wipe(self.company)
		self.key = "on"
		version = self.started_on()
		self.run_to_flip()
		self.assertEqual((_signature(self.company, version), _outliers(self.company, version)), expected)
		summary = _summary(self.company, version)
		self.assertEqual((summary["verdict"], summary["mode_effective"]), ("clean", "on"))
		counters = summary["counters"]
		self.assertEqual(
			(counters["candidates"], counters["open_built"], counters["open_fallback"]), (0, 0, "")
		)
		self.assertEqual(counters["open_units"], 1)


class OpenOnlyAllOpenCase(OpenOnlyBase):
	"""A company whose every invoice is open: every voucher is a candidate, and the open pass builds the full pass."""

	prefix_tag = "oopenall"

	@classmethod
	def build_data(cls) -> None:
		fx = cls.fx
		for _ in range(5):
			fx.invoice(terms=2)
		fx.invoice(side="Payable", terms=0)

	def test_every_invoice_is_a_candidate_and_rows_equal_off(self):
		self.key = "off"
		off = self.started().building_version
		self.run_full()
		expected = _signature(self.company, off)
		_wipe(self.company)
		self.key = "on"
		version = self.started_on()
		rows = self.finish(version)
		self.assertEqual(rows, expected)
		counters = _summary(self.company, version)["counters"]
		self.assertEqual(counters["open_fallback"], "")
		self.assertGreaterEqual(counters["candidates"], rebuild_reads.invoice_count(self.company))
		self.assertEqual(counters["open_built"], counters["built"])
