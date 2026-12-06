"""R1a-AC110: rebuild part 1 of the open-item index: start, phase 1, phase 2, site slot (design 4.2, 4.4, E-o;
plan T11, A3, A4, BN-15, BN-21, BN-22, BN-29).

A rebuild slice takes the writer lock, whose connection must see the Index State row, so the rows of these
tests are committed. They carry the `_JPC2_` prefix and the classes delete them in `tearDownClass`. No test
starts a worker: `frappe.enqueue` is replaced by a recorder.
"""

from collections import Counter
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

import frappe
from frappe.utils import add_days, getdate, now_datetime

from jarvis.payment_calendar.open_index import (
	change_sources,
	rebuild,
	rebuild_reads,
	state,
	voucher_build,
	writer,
)
from jarvis.payment_calendar.open_index import lock as lock_mod
from jarvis.payment_calendar.open_index.constants import (
	DEADLOCK_RETRIES,
	DOCTYPE_BOOK_MONTH,
	DOCTYPE_OPEN_DAY,
	DOCTYPE_OPEN_ITEM,
	DOCTYPE_OUTLIER,
	DOCTYPE_STATE,
	INDEX_FORMAT,
	INVOICE_DOCTYPE,
	LARGE_REBUILD_ROWS,
	REBUILD_SLICE_S,
)
from jarvis.payment_calendar.open_index.lock import site_lock
from jarvis.payment_calendar.open_index.window import choose_window, is_outlier
from jarvis.tests.payment_calendar_acceptance_support import run_isolated
from jarvis.tests.payment_calendar_fixtures import require_calendar_test_site
from jarvis.tests.pcal_v2_fixtures import V2Fixtures

PREFIX = "_JPC2_"
ITEM_TABLE = f"tab{DOCTYPE_OPEN_ITEM}"
DAY_TABLE = f"tab{DOCTYPE_OPEN_DAY}"
OUTLIER_TABLE = f"tab{DOCTYPE_OUTLIER}"
STATE_TABLE = f"tab{DOCTYPE_STATE}"
MONTH_TABLE = f"tab{DOCTYPE_BOOK_MONTH}"
NOW = datetime(2026, 12, 5, 12, 0, 0)
SI, PI = "Sales Invoice", "Purchase Invoice"


def _wipe(*companies: str) -> None:
	"""Remove every index row of the companies (committed)."""
	frappe.db.rollback()
	for company in companies:
		for table in (ITEM_TABLE, DAY_TABLE, OUTLIER_TABLE, MONTH_TABLE):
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


class RebuildBase(TestCase):
	"""One committed fixture company per class; every test starts from no index rows."""

	prefix_tag = "base"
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
		_wipe(self.company, *self.extra_companies)
		self.enqueue = MagicMock(return_value="job")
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
			return rebuild.run_rebuild_slice(company, _state_row(company).building_version)

	def run_until(self, phase: str, company=None, limit: int = 400) -> state.IndexState:
		"""Unit-sized slices until the checkpoint reads `phase`."""
		company = company or self.company
		for _ in range(limit):
			if self.phase(company) == phase:
				return _state_row(company)
			outcome = self.slice_once(company)
			self.assertIn(outcome, (rebuild.CONTINUE, rebuild.REPLAY), outcome)
		self.fail(f"phase {phase!r} not reached")

	def run_full(self, company=None) -> state.IndexState:
		"""Whole slices (the real budget) until the rebuild waits for the replay."""
		company = company or self.company
		for _ in range(10):
			outcome = rebuild.run_rebuild_slice(company, _state_row(company).building_version)
			if outcome == rebuild.REPLAY:
				return _state_row(company)
			self.assertEqual(outcome, rebuild.CONTINUE)
		self.fail("the rebuild did not reach the replay")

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
		self.assertTrue(args[0].endswith(".rebuild.run_rebuild_slice"))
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
		self.assertEqual(self.slice_once(), rebuild.CONTINUE)
		self.enqueue.assert_called_once()
		self.assertEqual(self.enqueue.call_args.kwargs["build_version"], row.building_version)

	def test_busy_lock_requeues(self):
		self.started()
		self.enqueue.reset_mock()
		with lock_mod.writer_lock(self.company):
			self.assertEqual(self.slice_once(), rebuild.BUSY)
		self.enqueue.assert_called_once()

	def test_failed_chunk_keeps_building_and_alerts(self):
		self.started()
		self.run_until("invoices")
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
		self.run_until("invoices")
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
		self.run_until("invoices")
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
		self.run_until("invoices")
		with (
			patch.object(writer, "apply", side_effect=RuntimeError("boom")),
			patch.object(frappe, "logger") as logger,
		):
			self.slice_once()
		kwargs = logger.return_value.warning.call_args_list[0].kwargs
		self.assertIsInstance(kwargs.get("exc_info"), RuntimeError)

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


class SiteSlotCase(RebuildBase):
	prefix_tag = "slot"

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
		_sql_set(company, building_large=1, building_heartbeat=frappe.utils.now_datetime() - age)
		return company

	def test_large_rebuild_waits_for_site_slot(self):
		holder = self.holder()
		self.large_start()
		self.assertEqual(self.phase(), "slot")
		self.enqueue.reset_mock()
		self.assertEqual(self.slice_once(), rebuild.WAITING)
		row = _state_row(self.company)
		self.assertEqual(row.rebuild_checkpoint["phase"], "slot")
		self.assertEqual(row.building_large, 0)
		self.assertEqual(_state_row(holder).building_large, 1)
		self.enqueue.assert_called_once()  # "retry next slice"
		self.assertEqual(_count(ITEM_TABLE, self.company), 0)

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
