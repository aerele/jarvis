# PLAN-QUESTION: D6 owns parity results. D3 tests the publish handoff and a committed active failure.
# PLAN-QUESTION: After recovery, record progress in the first batch's heartbeat before the next stop check.
"""R1c-AC62. The job and lock paths use committed rows on the disposable calendar test site."""

import errno
import json
import multiprocessing
import os
from collections import defaultdict
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import frappe
from frappe.installer import update_site_config
from redis.exceptions import RedisError

from jarvis.payment_calendar import read_log
from jarvis.payment_calendar.duck import build, changes, constants, files, gate, jobs, parity, read, source
from jarvis.payment_calendar.duck.lock import duck_lock
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.open_index import bench_slots, change_sources, keys, metrics, state
from jarvis.payment_calendar.open_index.constants import SIDES, STATE_TABLE
from jarvis.payment_calendar.open_index.jobs import company_hash
from jarvis.payment_calendar.open_index.lock import WriterBusy, site_lock
from jarvis.payment_calendar.v2 import book_sources, switches
from jarvis.payment_calendar.v2.constants import SYNC_ROWS_MAX
from jarvis.tests._frappe_local import patch_local
from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site
from jarvis.tests.pcal_v2_jobs_in_test import JobsInTest

NOW = datetime(2026, 12, 6, 12)
POSTING = date(2026, 12, 1)
DUE = date(2027, 1, 15)
EXACT = Decimal("100000001.123456789")
SI = "Sales Invoice"
PI = "Purchase Invoice"


def _set_state(company, **fields):
	assignments = ", ".join(f"`{field}` = %s" for field in fields)
	frappe.db.sql(f"UPDATE `{STATE_TABLE}` SET {assignments} WHERE name = %s", (*fields.values(), company))
	frappe.db.commit()


def _site_path(original, root):
	def path(*parts):
		return str(root) if parts == ("private", constants.DIR_NAME) else original(*parts)

	return path


@contextmanager
def _fresh_database():
	original = frappe.local.db
	frappe.connect(set_admin_as_user=False)
	second = frappe.local.db
	try:
		yield
	finally:
		frappe.local.db = original
		second.close()


@contextmanager
def _freeze_time(moment):
	clock = Mock(return_value=moment)
	with (
		patch.object(build, "now_datetime", clock),
		patch.object(changes, "now_datetime", clock),
		patch.object(change_sources, "now_datetime", clock),
	):
		yield clock


def _paused_slice(site, sites_path, root, company, build_id, committed, resume):
	frappe.init(site, sites_path=sites_path)
	frappe.connect()
	replace_batch = build._replace_batch
	batches = 0

	def pause_after_first(*args, **kwargs):
		nonlocal batches
		replace_batch(*args, **kwargs)
		batches += 1
		if batches == 1:
			committed.set()
			resume.wait(10)

	try:
		with (
			patch.object(frappe, "get_site_path", _site_path(frappe.get_site_path, root)),
			patch.object(gate, "site_ok", return_value=(True, None)),
			patch.object(read_log, "company_digest", company_hash),
			patch.object(build, "BATCH_VOUCHERS", 1),
			patch.object(build, "_replace_batch", side_effect=pause_after_first),
			patch.object(frappe, "enqueue", return_value="job"),
		):
			build.run_build_slice(company, build_id)
	finally:
		frappe.destroy()


class TestDuckRetryHandoff(TestCase):
	def test_recovery_keeps_candidate_between_remember_and_dispatch(self):
		company, build_id = "company", "candidate"
		row = SimpleNamespace(
			duck_build_status="verifying",
			duck_build_id=build_id,
			duck_build_heartbeat=NOW - 2 * constants.BUILD_STALE,
			duck_build_recoveries=constants.BUILD_RECOVERIES_MAX,
		)
		pending_key = (company, "duck_pending", build_id)
		values = {}
		clock = 0

		def redis_command(command, key, *args):
			if command == "SET":
				value, mode, ttl = args
				self.assertEqual(mode, "EX")
				values[key] = (value, clock + ttl)
				return True
			self.assertEqual(command, "GET")
			value, expires = values.get(key, (None, 0))
			return value if clock < expires else None

		def dispatch(*args, job_id, **kwargs):
			self.assertEqual(jobs.pending_build_job_id(company, build_id), job_id)
			self.assertEqual(build.recover_if_stale(company, row), "running")
			return True

		retry = {"build_id": build_id, "delay_s": 15, "retry_until": 2800}
		for enqueue, args, identity in (
			(jobs.enqueue_publish, (company,), {"checked_nonce": "nonce"}),
			(jobs.enqueue_parity, (company, "candidate"), {"name": "file", "nonce": "nonce"}),
		):
			with (
				self.subTest(enqueue=enqueue.__name__),
				patch.object(frappe, "cache", Mock(execute_command=redis_command)),
				patch.object(keys, "key", side_effect=lambda *parts: parts),
				patch.object(build, "now_datetime", return_value=NOW),
				patch.object(build, "_job_transaction", side_effect=nullcontext),
				patch.object(build, "_can_write", return_value=True),
				patch.object(switches, "chain_stopped", return_value=False),
				patch.object(build, "_fail_stale", return_value="failed") as fail,
				patch.object(jobs.index_jobs, "check_backlog"),
				patch.object(jobs.index_jobs, "chain_job_status", return_value=None) as status,
				patch.object(jobs.index_jobs, "_dispatch", side_effect=dispatch),
				patch.object(bench_slots, "renew"),
			):
				values.clear()
				clock = 0
				self.assertTrue(enqueue(*args, **identity, **retry))
				fail.assert_not_called()
				status.return_value = "finished"
				self.assertFalse(build.alive(company, row, NOW))
				status.return_value = None
				clock = 60
				self.assertIsNotNone(redis_command("GET", pending_key))
				self.assertEqual(build.recover_if_stale(company, row), "failed")
				fail.assert_called_once_with(company, row)


class TestDuckBuild(JobsInTest, TestCase):
	@classmethod
	def setUpClass(cls):
		if not is_calendar_test_site():
			raise AssertionError("DuckDB builds require the disposable local or CI test site.")
		prefix = f"_JPC2_{uuid4().hex[:12]}"
		cls.company, cls.peer = f"{prefix}_a", f"{prefix}_b"
		cls.invoices = {
			case: f"{prefix}_{case}"
			for case in (
				"same",
				"older",
				"return",
				"zero",
				"zero_return",
				"internal",
				"internal_other",
				"internal_null",
				"internal_empty",
				"draft",
			)
		}
		cls.schedule = f"{prefix}_schedule"
		cls.addClassCleanup(cls._delete_fixtures)
		for kind, case, overrides in (
			(SI, "same", {"base_net_total": EXACT, "is_opening": None}),
			(PI, "same", {}),
			(SI, "older", {"posting_date": date(2026, 11, 1)}),
			(SI, "return", {"is_return": 1, "return_against": cls.invoices["same"], "grand_total": "-20"}),
			(SI, "zero", {"grand_total": "0"}),
			(SI, "zero_return", {"is_return": 1, "grand_total": "0"}),
			(SI, "internal", {"is_internal_customer": 1, "represents_company": cls.company}),
			(SI, "internal_other", {"is_internal_customer": 1, "represents_company": cls.peer}),
			(SI, "internal_null", {"is_internal_customer": 1, "represents_company": None}),
			(SI, "internal_empty", {"is_internal_customer": 1, "represents_company": ""}),
			(SI, "draft", {"docstatus": 0}),
		):
			fields = {
				"name": cls.invoices[case],
				"company": cls.company,
				"posting_date": POSTING,
				"due_date": DUE,
				"docstatus": 1,
				"grand_total": "20",
				"base_net_total": "20",
				"base_grand_total": "20",
				"is_opening": "No",
				**overrides,
			}
			if case == "return":
				fields.update(base_net_total="-20", base_grand_total="-20")
			cls._insert(f"tab{kind}", fields)
		for parent, weights in (("same", ("1", "2")), ("return", ("20",))):
			for idx, weight in enumerate(weights, 1):
				cls._insert(
					"tabPayment Schedule",
					{
						"name": f"{cls.schedule}_{parent}_{idx}",
						"parent": cls.invoices[parent],
						"parenttype": SI,
						"parentfield": "payment_schedule",
						"idx": idx,
						"due_date": DUE,
						"base_payment_amount": weight,
					},
				)
		cls.tokens = {company: uuid4().hex for company in (cls.company, cls.peer)}
		for company, token in cls.tokens.items():
			cls._insert(
				STATE_TABLE,
				{"name": company, "company": company, "cache_token": token, "build_version": 1},
			)
		frappe.db.commit()
		blank = state.get(cls.company)
		cls.duck_defaults = {
			column: getattr(blank, column) for column in state.STATE_COLUMNS if column.startswith("duck_")
		}

	@classmethod
	def _delete_fixtures(cls):
		frappe.db.rollback()
		frappe.db.sql(
			"DELETE FROM `tabPayment Schedule` WHERE name IN %s",
			(
				tuple(
					f"{cls.schedule}_{parent}_{idx}"
					for parent, idx in (("same", 1), ("same", 2), ("return", 1))
				),
			),
		)
		for table in ("tabSales Invoice", "tabPurchase Invoice"):
			frappe.db.sql(f"DELETE FROM `{table}` WHERE name IN %s", (tuple(cls.invoices.values()),))
		frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name IN %s", ((cls.company, cls.peer),))
		frappe.db.commit()

	@staticmethod
	def _insert(table, fields):
		columns = ", ".join(f"`{column}`" for column in fields)
		values = ", ".join("%s" for _ in fields)
		frappe.db.sql(f"INSERT INTO `{table}` ({columns}) VALUES ({values})", tuple(fields.values()))

	def setUp(self):
		super().setUp()
		frappe.db.rollback()
		prefix = f"jarvis:pcal2:test:bench_build:{uuid4().hex}:"
		self.enterContext(patch.object(bench_slots, "_SLOT_PREFIX", prefix))
		self.addCleanup(frappe.cache.execute_command, "DEL", *(f"{prefix}{i}" for i in range(2)))
		gate.clear()
		self.addCleanup(self._reset_states)
		self.assertFalse(gate.stopped(), "The DuckDB stop key must be clear on the test site.")
		base = Path(frappe.get_site_path("private", constants.DIR_NAME)).absolute()
		base.mkdir(mode=0o700, exist_ok=True)
		area = TemporaryDirectory(prefix="_JPC2_", dir=base)
		self.addCleanup(area.cleanup)
		self.root = Path(area.name) / constants.DIR_NAME
		self._patch(frappe, "get_site_path", _site_path(frappe.get_site_path, self.root))
		self.real_site_ok = gate.site_ok
		self._patch(gate, "site_ok", Mock(return_value=(True, None)))
		self._patch(files, "free_ok", Mock(return_value=True))
		self._patch(read_log, "company_digest", company_hash)
		self.real_identity = gate.identity
		self._patch(gate, "identity", self._identity)
		self.enqueue = self._patch(frappe, "enqueue", Mock(return_value="job"))
		self.alert = self._patch(build.metrics, "queue_alert", Mock())
		self.names = []
		new_name = files.new_name
		self._patch(files, "new_name", lambda: self._remember_name(new_name()))
		self.addCleanup(self._delete_files)

	def _patch(self, obj, name, value):
		patcher = patch.object(obj, name, value)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def _reset_states(self):
		frappe.db.rollback()
		for company, token in self.tokens.items():
			build_id = self._row(company).duck_build_id
			if build_id:
				frappe.cache.execute_command(
					"DEL",
					keys.key(company, "duck_pending", build_id),
					switches._chain_stopped_key(company, "duck", build_id),
				)
			_set_state(company, cache_token=token, **self.duck_defaults)
			frappe.cache.execute_command(
				"DEL",
				keys.key(company, "duck_parity_alive"),
				keys.key(company, "duck_flip_misses"),
			)

	def _remember_name(self, name):
		self.names.append(name)
		return name

	def _delete_files(self):
		for name in self.names:
			with duck_lock(name):
				files.delete_family(name)

	def _identity(self, company, row):
		return gate.Identity(
			files.format_id(), row.cache_token, "settings", 2, read_log.company_digest(company)
		)

	def _row(self, company=None):
		frappe.db.rollback()
		return state.get(company or self.company)

	def _start(self, company=None):
		company = company or self.company
		self.assertEqual(build.start_build(company, "manual"), "started")
		return self._row(company)

	def _slice(self, row):
		build.run_build_slice(row.company, row.duck_build_id)
		return self._row(row.company)

	def _verify(self):
		row = self._slice(self._start())
		self.assertEqual(row.duck_build_status, "verifying")
		return row

	def _publish(self, row):
		self.addCleanup(
			frappe.cache.execute_command, "DEL", keys.key(row.company, "duck_pending", row.duck_build_id)
		)
		return build.publish(row.company, row.duck_build_id, row.duck_build_nonce)

	def _meta(self, name):
		with files.connect(name, writer=False) as conn:
			return files.read_meta(conn)

	def _expire(self, row):
		_set_state(row.company, duck_build_heartbeat=NOW - constants.BUILD_STALE - timedelta(seconds=1))
		return self._row(row.company)

	def _one_batch(self, row):
		with patch.object(build, "BATCH_VOUCHERS", 1), patch.object(build, "BUILD_SLICE_S", 0):
			return self._slice(row)

	def _set_stop_key(self):
		config = Path(frappe.get_site_path("site_config.json"))
		prior = json.loads(config.read_text()).get(constants.DISABLE_KEY, "None")

		def restore():
			update_site_config(constants.DISABLE_KEY, prior, validate=False)

		self.addCleanup(restore)
		update_site_config(constants.DISABLE_KEY, 1, validate=False)
		return restore

	def test_first_build_then_verify_then_copy_then_publish(self):
		row = self._start()
		self.assertNotEqual(row.duck_pair_status, "ready")
		self.assertFalse(files.path_of(row.duck_build_file2).exists())
		self.assertEqual(build.publish(self.company, row.duck_build_id, "too_early"), "superseded")
		row = self._slice(row)
		self.assertEqual(row.duck_build_status, "verifying")
		self.assertFalse(files.path_of(row.duck_build_file2).exists())
		self.assertEqual(self.enqueue.call_args.kwargs["target"], "candidate")
		self.assertEqual(self.enqueue.call_args.kwargs["queue"], "long")
		self.assertEqual(self._publish(row), "published")
		pair = self._row()
		self.assertEqual((pair.duck_active, pair.duck_pair_status), ("a", "ready"))
		self.assertEqual((pair.duck_file_a, pair.duck_file_b), (row.duck_build_file, row.duck_build_file2))
		for name in (pair.duck_file_a, pair.duck_file_b):
			meta = self._meta(name)
			self.assertEqual(
				(meta["state"], meta["file_id"], meta["nonce"]), ("clean", name, row.duck_build_nonce)
			)

	def test_publish_in_fresh_worker_after_delayed_parity(self):
		with _freeze_time(NOW):
			row = self._verify()
		with _freeze_time(NOW + timedelta(days=1)), _fresh_database():
			self.assertEqual(self._publish(row), "published")
		self.assertEqual(self._row().duck_pair_id, row.duck_build_id)

	def test_real_build_publish_read_matches_mariadb_days(self):
		before = self._row()
		self._insert(
			"tabCompany",
			{
				"name": self.company,
				"company_name": self.company,
				"abbr": company_hash(self.company)[:5],
				"default_currency": "INR",
			},
		)
		self.addCleanup(self._delete_test_company)
		window = dict(
			window_set=1, lmin_receivable=-90, lmax_receivable=90, lmin_payable=-90, lmax_payable=90
		)
		self.addCleanup(_set_state, self.company, **{field: getattr(before, field) for field in window})
		_set_state(self.company, **window)
		with (
			patch_local("request_cache", defaultdict(dict)),
			patch.object(gate, "identity", self.real_identity),
			patch.object(parity, "now_datetime", return_value=datetime(2027, 1, 15, 12)),
			patch.object(read, "_host", return_value=f"pcal-build-{company_hash(self.company)}"),
		):
			candidate = self._verify()
			self.assertEqual(
				parity.check(
					self.company,
					"candidate",
					name=candidate.duck_build_file,
					nonce=candidate.duck_build_nonce,
					build_id=candidate.duck_build_id,
				),
				"pass",
			)
			self.assertEqual(self.enqueue.call_args.args[0], jobs.METHODS["publish"])
			self.assertEqual(self._publish(candidate), "published")
			row = self._row()
			snap = SimpleNamespace(company=self.company, state=row, build_version=row.build_version)
			months = ["2026-11", "2026-12", "2027-01"]
			for side in SIDES:
				for basis in ("posting", "due"):
					with self.subTest(side=side, basis=basis):
						answers = read.month_sums(self.company, side, basis, months, snap, SYNC_ROWS_MAX)
						self.assertEqual(list(answers), months)
						self.assertEqual(
							[answer.source for answer in answers.values()], ["duck"] * len(months)
						)
						expected = book_sources.compute_days(
							self.company,
							side,
							basis,
							date(2026, 11, 1),
							date(2027, 2, 1),
							snap,
							book_sources.book_window(snap, side, basis),
						)
						self.assertTrue(expected)
						self.assertEqual(
							{day: sums for answer in answers.values() for day, sums in answer.sums.items()},
							expected,
						)

	def _delete_test_company(self):
		frappe.db.sql("DELETE FROM `tabCompany` WHERE name = %s", (self.company,))
		frappe.db.commit()

	def test_no_empty_wm0_file_ever(self):
		with patch.object(change_sources, "next_watermark", return_value=None), _freeze_time(NOW):
			row = self._start(self.peer)
			self.assertEqual(row.duck_build_wm, NOW)
			self.assertEqual(self._meta(row.duck_build_file)["state"], "dirty")
			row = self._slice(row)
		self.assertEqual(self._meta(row.duck_build_file)["wm"], NOW.isoformat(timespec="microseconds"))

	def test_build_id_mismatch_stops(self):
		row = self._start()
		self.enqueue.reset_mock()
		with patch.object(files, "connect", wraps=files.connect) as connect:
			build.run_build_slice(self.company, "old")
		connect.assert_not_called()
		self.enqueue.assert_not_called()
		self.assertEqual(self._row().duck_build_id, row.duck_build_id)

	def test_missing_build_file_not_recreated(self):
		row = self._start()
		with duck_lock(row.duck_build_file):
			files.delete_family(row.duck_build_file)
		self.assertEqual(self._slice(row).duck_build_status, "failed")
		self.assertFalse(files.path_of(row.duck_build_file).exists())

	def test_reserved_name_collision_keeps_existing_file(self):
		row = self._start()
		name = row.duck_build_file
		before = self._meta(name)
		_set_state(self.company, duck_build_status="none")
		self.enqueue.reset_mock()
		with patch.object(files, "new_name", side_effect=[name, row.duck_build_file2]):
			self.assertEqual(build.start_build(self.company, "manual"), "busy")
		self.assertEqual(self._meta(name), before)
		self.enqueue.assert_not_called()

	def test_rebuild_new_name_old_pair_serves(self):
		self.assertEqual(self._publish(self._verify()), "published")
		old = self._row()
		new = self._start()
		self.assertEqual(new.duck_pair_status, "ready")
		self.assertEqual(new.duck_file_a, old.duck_file_a)
		self.assertNotIn(new.duck_build_file, (old.duck_file_a, old.duck_file_b))
		self.assertEqual(self._meta(new.duck_file_a)["nonce"], old.duck_nonce_a)

	def test_start_build_noop_while_heartbeat_fresh(self):
		self._start()
		self.enqueue.reset_mock()
		self.assertEqual(build.start_build(self.company, "manual"), "running")
		self.enqueue.assert_not_called()

	def test_two_companies_overlap_one_build_per_site(self):
		self._start()
		self.assertEqual(build.start_build(self.peer, "manual"), "busy")

	def test_duck_build_busy_when_bench_full(self):
		self.assertTrue(bench_slots.claim("index-holder", "index"))
		self.assertTrue(bench_slots.claim("duck-holder", "duck"))
		self.assertEqual(build.start_build(self.company, "manual"), "busy")
		self.enqueue.assert_not_called()
		self.assertFalse(self._row().duck_build_id)
		self.assertFalse(self.names)

	def test_failed_renewal_duck_busy_resumable(self):
		self.enterContext(patch.object(bench_slots.constants, "BENCH_BUILD_SLOTS", 1))
		with _freeze_time(NOW):
			row = self._start()
		self.enqueue.reset_mock()
		write_batch = build._replace_batch

		def replace_slot(*args, **kwargs):
			write_batch(*args, **kwargs)
			bench_slots.release(self.company, "duck")
			self.assertTrue(bench_slots.claim("other-bench-holder", "index"))

		with (
			patch.object(build, "_replace_batch", side_effect=replace_slot),
			patch.object(build, "BATCH_VOUCHERS", 1),
			patch.object(build, "BUILD_SLICE_S", 0),
		):
			self.assertEqual(build.run_build_slice(self.company, row.duck_build_id), "busy")
		self.enqueue.assert_not_called()
		self.assertEqual(self._row().duck_build_id, row.duck_build_id)
		self.assertEqual(self._row().duck_build_heartbeat, row.duck_build_heartbeat)
		self.assertTrue(self._meta(row.duck_build_file)["build_cursor"])
		bench_slots.release("other-bench-holder", "index")
		with _freeze_time(NOW + constants.BUILD_STALE + timedelta(seconds=1)):
			self.assertEqual(build.recover_if_stale(self.company, self._row()), "resumed")
		row = self._slice(self._row())
		self.assertEqual(row.duck_build_status, "verifying")

		copy = files.copy

		def replace_slot_during_copy(*args, **kwargs):
			copy(*args, **kwargs)
			bench_slots.release(self.company, "duck")
			self.assertTrue(bench_slots.claim("other-bench-holder", "index"))

		with patch.object(files, "copy", side_effect=replace_slot_during_copy):
			self.assertEqual(self._publish(row), "busy")
		self.assertEqual(self._row().duck_build_status, "verifying")
		self.assertEqual(self._row().duck_build_id, row.duck_build_id)
		bench_slots.release("other-bench-holder", "index")
		self.assertEqual(self._publish(row), "published")
		self.assertTrue(bench_slots.available())
		self.assertFalse(self._row(self.peer).duck_build_status)

	def test_site_count_sees_commit_made_after_caller_snapshot(self):
		@contextmanager
		def raced(name):
			with site_lock(name) as held:
				frappe.db.sql(f"SELECT name FROM `{STATE_TABLE}` WHERE name = %s", (self.peer,))
				with _fresh_database():
					_set_state(
						self.peer, duck_build_status="building", duck_build_heartbeat=build.now_datetime()
					)
				self.assertFalse(state.get(self.peer).duck_build_status)
				yield held

		with patch.object(build, "site_lock", raced):
			self.assertEqual(build.start_build(self.company, "manual"), "busy")
		self.enqueue.assert_not_called()

	def test_busy_does_not_requeue(self):
		with site_lock("pcal2_duck_build"):
			self.assertEqual(build.start_build(self.company, "manual"), "busy")
		self.enqueue.assert_not_called()
		self.assertEqual(self.names, [])

	def test_start_build_asserts_no_pending_writes(self):
		frappe.db.sql(
			f"UPDATE `{STATE_TABLE}` SET duck_reason = %s WHERE name = %s", ("pending", self.company)
		)
		with self.assertRaises(build.PendingWrites):
			build.start_build(self.company, "manual")
		result = frappe.db.sql(f"SELECT duck_reason FROM `{STATE_TABLE}` WHERE name = %s", (self.company,))
		self.assertEqual(result[0][0], "pending")
		frappe.db.rollback()
		callback = Mock()
		frappe.db.after_commit.add(callback)
		with self.assertRaises(build.PendingWrites):
			build.start_build(self.company, "manual")
		frappe.db.commit()
		callback.assert_called_once()

	def test_caller_writes_survive_start_build(self):
		_set_state(self.company, duck_pair_status="unusable", duck_reason="parity")
		self.assertEqual(build.start_build(self.company, "parity"), "started")
		self.assertEqual(self._row().duck_pair_status, "unusable")

	def test_auto_start_refused_24h_after_failure_manual_allowed(self):
		with _freeze_time(NOW):
			_set_state(self.company, duck_build_failed_at=NOW - timedelta(hours=23))
			self.assertEqual(build.start_build(self.company, "initial"), "refused")
			self._start()

	def test_markers_refuse_only_inside_backoff(self):
		for company, reason, field, value in (
			(self.company, "identity", "rebuild_fp", "settings"),
			(self.peer, "restore", "restore_nonce", "nonce"),
		):
			with self.subTest(reason=reason), _freeze_time(NOW):
				_set_state(company, duck_build_failed_at=NOW - timedelta(hours=1), **{f"duck_{field}": value})
				self.assertEqual(build.start_build(company, reason, **{field: value}), "refused")
				_set_state(company, duck_build_failed_at=NOW - timedelta(hours=24))
				self.assertEqual(build.start_build(company, reason, **{field: value}), "started")
				_set_state(company, duck_build_status="none")

	def test_marker_written_only_on_started(self):
		with _freeze_time(NOW):
			_set_state(self.company, duck_restore_nonce="previous")
			with site_lock("pcal2_duck_build"):
				self.assertEqual(build.start_build(self.company, "restore", restore_nonce="new"), "busy")
			_set_state(self.company, duck_build_failed_at=NOW)
			self.assertEqual(build.start_build(self.company, "restore", restore_nonce="new"), "refused")
			_set_state(self.company, duck_build_failed_at=None)
			row = self._start()
			self.assertEqual(build.start_build(self.company, "restore", restore_nonce="new"), "running")
			self._expire(row)
			self.assertEqual(build.start_build(self.company, "restore", restore_nonce="new"), "resumed")
			_set_state(self.company, duck_build_status="none", duck_auto_day=NOW.date(), duck_auto_count=3)
			self.assertEqual(build.start_build(self.company, "restore", restore_nonce="new"), "capped")
			self.assertEqual(self._row().duck_restore_nonce, "previous")

	def test_daily_cap_across_reasons_unusable_one_alert(self):
		with _freeze_time(NOW):
			_set_state(self.company, duck_pair_status="ready", duck_pair_id="old")
			for reason in ("restore", "inactive_unreadable", "turn_size"):
				self.assertEqual(build.start_build(self.company, reason), "started")
				_set_state(self.company, duck_build_status="none")
			self.assertEqual(build.start_build(self.company, "parity"), "capped")
			self.assertEqual(build.start_build(self.company, "compact"), "capped")
			self.assertEqual(self._row().duck_pair_status, "unusable")
			self.assertEqual([call.args[0] for call in self.alert.call_args_list], ["duck_rebuild_cap"])
			self._start()
			_set_state(self.company, duck_build_status="none")
		with _freeze_time(NOW + timedelta(days=1)):
			self.assertEqual(build.start_build(self.company, "initial"), "started")
		self.assertEqual(self._row().duck_auto_count, 1)

	def test_stale_building_resumes_same_build_id_from_cursor(self):
		with _freeze_time(NOW):
			row = self._one_batch(self._start())
			cursor = self._meta(row.duck_build_file)["build_cursor"]
			self._expire(row)
			self.assertEqual(build.start_build(self.company, "manual"), "resumed")
			self.assertEqual(self._row().duck_build_id, row.duck_build_id)
			self.assertEqual(self._meta(row.duck_build_file)["build_cursor"], cursor)
			self.assertEqual(self.enqueue.call_args.kwargs["build_id"], row.duck_build_id)
			self.assertEqual(self._slice(row).duck_build_status, "verifying")

	def test_stale_verifying_requeues_candidate_parity(self):
		with _freeze_time(NOW):
			row = self._expire(self._verify())
			self.assertEqual(build.recover_if_stale(self.company, row), "resumed")
			self.assertEqual(self.enqueue.call_args.kwargs["name"], row.duck_build_file)
			self.assertEqual(self.enqueue.call_args.kwargs["nonce"], row.duck_build_nonce)

	def test_parity_recovery_job_id_differs_from_dead_run(self):
		with _freeze_time(NOW):
			row = self._verify()
			original = self.enqueue.call_args.kwargs["job_id"]
			self.assertEqual(build.recover_if_stale(self.company, self._expire(row)), "resumed")
			self.assertNotEqual(self.enqueue.call_args.kwargs["job_id"], original)

	def test_two_stale_recoveries_then_failed_with_backoff(self):
		with _freeze_time(NOW):
			row = self._start()
			first_id = self.enqueue.call_args.kwargs["job_id"]
			for count in (1, 2):
				self.assertEqual(build.recover_if_stale(self.company, self._expire(row)), "resumed")
				self.assertEqual(self._row().duck_build_recoveries, count)
				new_id = self.enqueue.call_args.kwargs["job_id"]
				self.assertNotEqual(new_id, first_id)
				first_id = new_id
			self.assertEqual(build.recover_if_stale(self.company, self._expire(row)), "failed")
			self.assertEqual(self._row().duck_build_failed_at, NOW)
			self.assertEqual(build.start_build(self.company, "initial"), "refused")

	def test_stale_build_with_missing_file_starts_new_build(self):
		with _freeze_time(NOW):
			row = self._expire(self._start())
			with duck_lock(row.duck_build_file):
				files.delete_family(row.duck_build_file)
			new = self._start()
		self.assertNotEqual(new.duck_build_id, row.duck_build_id)
		self.assertIsNone(new.duck_build_failed_at)

	def test_alive_fresh_heartbeat_or_parity_key_only(self):
		with _freeze_time(NOW):
			row = self._start()
			with patch.object(frappe.cache, "execute_command", side_effect=AssertionError):
				self.assertTrue(build.alive(self.company, row, NOW))
			row = self._expire(row)
			key = keys.key(self.company, "duck_parity_alive")
			frappe.cache.execute_command("SET", key, row.duck_build_id, "EX", 60)
			self.assertTrue(build.alive(self.company, row, NOW))
			frappe.cache.execute_command("SET", key, "another", "EX", 60)
			self.assertFalse(build.alive(self.company, row, NOW))
			with patch.object(frappe.cache, "execute_command", side_effect=RedisError):
				self.assertTrue(build.alive(self.company, row, NOW))
				row.duck_build_status = "failed"
				self.assertFalse(build.alive(self.company, row, NOW))

	def test_queued_continuation_not_recovered_inside_build_stale(self):
		with _freeze_time(NOW):
			row = self._one_batch(self._start())
		with _freeze_time(NOW + timedelta(minutes=19)):
			self.assertEqual(build.start_build(self.company, "manual"), "running")
		self.assertEqual(self._row().duck_build_recoveries, row.duck_build_recoveries)

	def test_duck_alive_while_continuation_queued(self):
		with _freeze_time(NOW):
			row = self._one_batch(self._start())
			job_id = self.enqueue.call_args.kwargs["job_id"]
			pending = keys.key(self.company, "duck_pending", row.duck_build_id)
			self.assertEqual(frappe.cache.execute_command("GET", pending), job_id.encode())
			self.assertGreater(frappe.cache.execute_command("TTL", pending), 5 * 3600)
			row = self._expire(row)
			with patch.object(jobs.index_jobs, "chain_job_status", return_value="queued") as status:
				self.enqueue.reset_mock()
				self.assertTrue(build.alive(self.company, row, NOW))
				self.assertEqual(build.recover_if_stale(self.company, row), "running")
			status.assert_called_with(job_id)
			self.enqueue.assert_not_called()
			with patch.object(jobs.index_jobs, "chain_job_status", return_value=None):
				self.assertFalse(build.alive(self.company, row, NOW))

	def test_duck_parity_retry_is_alive_and_checked_for_backlog_after_memo_expires(self):
		row = self._verify()
		with _freeze_time(NOW):
			row = self._expire(row)
			for _ in range(2):
				self.assertTrue(
					jobs.enqueue_parity(
						self.company,
						"candidate",
						name=row.duck_build_file,
						nonce=row.duck_build_nonce,
						build_id=row.duck_build_id,
						delay_s=jobs.PARITY_RETRY_DELAY_S,
						retry_until=2800,
					)
				)
			first, second = self.enqueue.call_args_list[-2:]
			job_id = second.kwargs["job_id"]
			self.assertNotEqual(first.kwargs["job_id"], job_id)
			self.assertEqual(jobs.pending_build_job_id(self.company, row.duck_build_id), job_id)
			with (
				patch.object(jobs, "now_datetime", return_value=NOW),
				patch.object(jobs.index_jobs, "check_backlog") as backlog,
				patch.object(
					jobs.index_jobs,
					"chain_job_status",
					side_effect=lambda id_: "queued" if id_ == job_id else None,
				),
				patch.object(build, "recover_if_stale") as recover,
			):
				self.assertTrue(build.alive(self.company, row, NOW))
				jobs._schedule_company(self.company, build)
			backlog.assert_called_once_with(job_id, self.company)
			recover.assert_not_called()

	def test_duck_recovery_after_stop_does_not_count_at_cap(self):
		with _freeze_time(NOW):
			row = self._expire(self._start())
			_set_state(self.company, duck_build_recoveries=constants.BUILD_RECOVERIES_MAX)
			with patch.object(switches, "jobs_allowed", return_value=False):
				self.assertEqual(
					frappe.get_attr(jobs.METHODS["build_slice"])(self.company, build_id=row.duck_build_id),
					"stopped",
				)
			self.assertEqual(build.recover_if_stale(self.company, self._row()), "resumed")
			self.assertEqual(self._row().duck_build_recoveries, constants.BUILD_RECOVERIES_MAX)
			self.assertFalse(switches.chain_stopped(self.company, "duck", row.duck_build_id))
			self.assertEqual(build.recover_if_stale(self.company, self._expire(row)), "failed")

	def _maintenance_slice(self, row):
		"""One real-budget slice with maintenance on: BATCH_VOUCHERS=1, the real BUILD_SLICE_S."""
		with (
			patch.object(build, "BATCH_VOUCHERS", 1),
			patch.object(switches, "maintenance_on", return_value=True),
			patch.object(build, "_replace_batch", wraps=build._replace_batch) as batch,
		):
			outcome = build.run_build_slice(row.company, row.duck_build_id)
		return outcome, batch.call_count, self._row(row.company)

	def test_maintenance_stops_build_slice_after_one_batch(self):
		with _freeze_time(NOW):
			row = self._start()
			self.assertFalse(switches.chain_stopped(self.company, "duck", row.duck_build_id))
			self.enqueue.reset_mock()
			before = self._meta(row.duck_build_file).get("build_cursor")
			outcome, batches, row = self._maintenance_slice(row)
		self.assertEqual((outcome, batches), ("stopped", 1))
		self.assertEqual(row.duck_build_status, "building")
		self.assertNotEqual(self._meta(row.duck_build_file)["build_cursor"], before)
		self.enqueue.assert_not_called()
		self.assertTrue(switches.chain_stopped(self.company, "duck", row.duck_build_id))
		self.assertTrue(switches.consume_chain_stopped(self.company, "duck", row.duck_build_id))

	def test_duck_recovery_after_maintenance_is_free(self):
		with _freeze_time(NOW) as clock:
			row = self._start()
			outcome, _, row = self._maintenance_slice(row)
			self.assertEqual(outcome, "stopped")
			_set_state(self.company, duck_build_recoveries=1)
			clock.return_value += constants.BUILD_STALE + timedelta(seconds=1)
			self.assertEqual(build.recover_if_stale(self.company, self._row()), "resumed")
			self.assertEqual(self._row().duck_build_recoveries, 1)
			self.assertFalse(switches.chain_stopped(self.company, "duck", row.duck_build_id))
			clock.return_value += constants.BUILD_STALE + timedelta(seconds=1)
			self.assertEqual(build.recover_if_stale(self.company, self._row()), "resumed")
			self.assertEqual(self._row().duck_build_recoveries, 2)

	def test_maintenance_stop_after_a_recovery_leaves_no_recovery_count(self):
		with _freeze_time(NOW):
			row = self._expire(self._start())
			self.assertEqual(build.recover_if_stale(self.company, row), "resumed")
			self.assertEqual(self._row().duck_build_recoveries, 1)
			outcome, batches, row = self._maintenance_slice(row)
		self.assertEqual((outcome, batches), ("stopped", 1))
		self.assertEqual(row.duck_build_recoveries, 0)

	def test_maintenance_stop_metrics_line_has_reason(self):
		with _freeze_time(NOW):
			row = self._start()
			line = MagicMock()
			with patch.object(metrics, "metrics_line", line):
				self._maintenance_slice(row)
		fields = next(call.kwargs for call in line.call_args_list if call.args[0] == "duck_build_slice")
		self.assertEqual((fields["outcome"], fields["reason"]), ("stopped", "maintenance"))

	def test_gate_stopped_metrics_line_has_no_maintenance_reason(self):
		with _freeze_time(NOW):
			row = self._start()
			line = MagicMock()
			with (
				patch.object(gate, "stopped", return_value=True),
				patch.object(metrics, "metrics_line", line),
			):
				outcome = build.run_build_slice(row.company, row.duck_build_id)
			self.assertEqual(outcome, "stopped")
		fields = next(call.kwargs for call in line.call_args_list if call.args[0] == "duck_build_slice")
		self.assertEqual(fields["outcome"], "stopped")
		self.assertNotIn("reason", fields)

	def test_mark_verifying_in_maintenance_stops_and_sets_the_marker(self):
		row = self._start()
		with patch.object(switches, "maintenance_on", return_value=True):
			outcome = build._mark_verifying(self.company, row, "nonce", {}, 0, Mock())
		self.assertEqual(outcome, "stopped")
		self.assertTrue(switches.chain_stopped(self.company, "duck", row.duck_build_id))
		self.assertEqual(self._row().duck_build_status, "building")

	def test_recoveries_reset_when_cursor_advances(self):
		with _freeze_time(NOW) as clock:
			row = self._start()
			write_batch = build._replace_batch
			for _ in range(3):
				clock.return_value += constants.BUILD_STALE + timedelta(seconds=1)
				self.assertEqual(build.recover_if_stale(self.company, self._row()), "resumed")
				restore = None

				def stop_after_batch(*args, **kwargs):
					nonlocal restore
					write_batch(*args, **kwargs)
					restore = self._set_stop_key()

				try:
					with (
						patch.object(build, "BATCH_VOUCHERS", 1),
						patch.object(build, "_replace_batch", side_effect=stop_after_batch) as batch,
					):
						row = self._slice(row)
					batch.assert_called_once()
					self.assertEqual(row.duck_build_status, "building")
				finally:
					if restore is not None:
						restore()
				self.assertEqual(row.duck_build_recoveries, 0)
			self.assertEqual(self._slice(row).duck_build_status, "verifying")

	def test_resume_obeys_site_builds_busy_not_a_recovery(self):
		with _freeze_time(NOW):
			row = self._expire(self._start())
			self._start(self.peer)
			self.enqueue.reset_mock()
			self.assertEqual(build.recover_if_stale(self.company, row), "busy")
			self.assertEqual(self._row().duck_build_recoveries, 0)
			self.enqueue.assert_not_called()

	def test_heartbeat_written_before_continuation_and_parity_enqueue(self):
		def record(method, **kwargs):
			self.assertEqual(frappe.db.transaction_writes, 0)
			row = self._row()
			self.assertEqual(row.duck_build_heartbeat, build.now_datetime())
			self.assertEqual(row.duck_build_status, "verifying" if kwargs.get("target") else "building")
			if not kwargs.get("target"):
				self.assertIn("job_id", kwargs)
			return "job"

		with _freeze_time(NOW):
			row = self._start()
		self.enqueue.side_effect = record
		with _freeze_time(NOW + timedelta(minutes=1)):
			row = self._one_batch(row)
		with _freeze_time(NOW + timedelta(minutes=2)):
			self._slice(row)

	def test_source_return_with_raw_schedule_row_one_synthetic_term(self):
		row = self._verify()
		with files.connect(row.duck_build_file, writer=False) as conn:
			rows = conn.execute(
				"SELECT due_date, term_idx, g FROM due WHERE voucher = ?", [self.invoices["return"]]
			)
			self.assertEqual(rows.fetchall(), [(POSTING, 0, Decimal("-20"))])

	def test_heartbeat_cas_on_build_id_replaced_build_stops(self):
		row = self._start()
		self.enqueue.reset_mock()
		write_batch = build._replace_batch

		def replace_id(*args, **kwargs):
			write_batch(*args, **kwargs)
			_set_state(self.company, duck_build_id="replacement")

		with patch.object(build, "_replace_batch", side_effect=replace_id):
			row = self._one_batch(row)
		self.assertEqual(row.duck_build_id, "replacement")
		self.assertEqual(row.duck_build_status, "building")
		self.enqueue.assert_not_called()

	def test_publish_rereads_under_name2_lock_superseded(self):
		row = self._verify()

		@contextmanager
		def raced(name):
			_set_state(self.company, duck_build_id="replacement")
			with duck_lock(name) as held:
				yield held

		with patch.object(build, "duck_lock", raced), patch.object(files, "copy", wraps=files.copy) as copy:
			self.assertEqual(self._publish(row), "superseded")
		copy.assert_not_called()

	def test_publish_cas_fail_deletes_only_unnamed_name2(self):
		for keep_name in (False, True):
			with self.subTest(keep_name=keep_name):
				row = self._verify()
				copy_file = files.copy

				def raced(src, dst):
					copy_file(src, dst)
					_set_state(
						self.company, duck_build_id="replacement", duck_build_file2=dst if keep_name else None
					)

				with patch.object(files, "copy", side_effect=raced):
					self.assertEqual(self._publish(row), "superseded")
				self.assertEqual(files.path_of(row.duck_build_file2).exists(), keep_name)
				_set_state(self.company, duck_build_status="none")

	def test_publish_retries_writer_save_without_recopying(self):
		row = self._verify()
		writer_lock = build.writer_lock
		self.enqueue.reset_mock()
		with (
			patch.object(build, "writer_lock", side_effect=[WriterBusy(), writer_lock(self.company)]),
			patch.object(build, "sleep") as pause,
			patch.object(files, "copy", wraps=files.copy) as copy_file,
		):
			self.assertEqual(self._publish(row), "published")
		pause.assert_called_once_with(constants.FLIP_BACKOFF_S[0])
		copy_file.assert_called_once()
		self.enqueue.assert_not_called()

	def test_publish_writer_wait_requeues_without_stale_recovery(self):
		row = self._verify()
		_set_state(self.company, duck_build_recoveries=constants.BUILD_RECOVERIES_MAX)
		self.enqueue.reset_mock()
		with (
			patch.object(build, "writer_lock", side_effect=WriterBusy()) as writer,
			patch.object(build, "sleep") as pause,
		):
			self.assertEqual(self._publish(row), "retry")
		self.assertEqual(writer.call_count, 1 + len(constants.FLIP_BACKOFF_S))
		self.assertEqual([entry.args[0] for entry in pause.call_args_list], list(constants.FLIP_BACKOFF_S))
		method = self.enqueue.call_args
		self.assertEqual(method.args[0], jobs.METHODS["publish"])
		kwargs = method.kwargs
		self.assertEqual(kwargs["build_id"], row.duck_build_id)
		self.assertEqual(kwargs["checked_nonce"], row.duck_build_nonce)
		self.assertGreater(kwargs["delay_s"], 0)
		job_id = kwargs["job_id"]
		self.assertEqual(jobs.pending_build_job_id(self.company, row.duck_build_id), job_id)
		with _freeze_time(NOW):
			stale = self._expire(row)
			with patch.object(
				jobs.index_jobs,
				"chain_job_status",
				side_effect=lambda pending_id: "queued" if pending_id == job_id else None,
			) as status:
				self.assertEqual(build.recover_if_stale(self.company, stale), "running")
		status.assert_called_once_with(job_id)
		self.assertEqual(self._row().duck_build_recoveries, constants.BUILD_RECOVERIES_MAX)
		self.assertIsNone(self._row().duck_build_failed_at)
		with patch.object(build, "sleep") as pause:
			self.assertEqual(
				frappe.get_attr(method.args[0])(
					self.company,
					build_id=row.duck_build_id,
					checked_nonce=row.duck_build_nonce,
					delay_s=kwargs["delay_s"],
					retry_until=kwargs["retry_until"],
				),
				"published",
			)
		pause.assert_called_once_with(kwargs["delay_s"])

	def test_publish_writer_retry_stops_after_deadline(self):
		row = self._verify()
		clock = Mock(return_value=1000)
		self.enqueue.reset_mock()
		with (
			patch.object(build, "time", clock),
			patch.object(build, "writer_lock", side_effect=WriterBusy()),
			patch.object(build, "sleep"),
		):
			self.assertEqual(self._publish(row), "retry")
			first = self.enqueue.call_args
			retry = {
				key: first.kwargs[key]
				for key in ("company", "build_id", "checked_nonce", "delay_s", "retry_until")
			}
			self.assertEqual(retry["retry_until"], 2800)
			run = frappe.get_attr(first.args[0])
			clock.return_value = 2000
			self.assertEqual(run(**retry), "retry")
			second = self.enqueue.call_args
			self.assertEqual(second.kwargs["retry_until"], retry["retry_until"])
			self.assertNotEqual(first.kwargs["job_id"], second.kwargs["job_id"])
			self.assertEqual(
				jobs.pending_build_job_id(self.company, row.duck_build_id), second.kwargs["job_id"]
			)
			self.assertTrue(bench_slots.renew(self.company, "duck"))
			clock.side_effect = (2799, 2801)
			self.assertEqual(run(**retry), "retry_expired")
		self.assertEqual(self.enqueue.call_count, 2)
		self.alert.assert_called_once_with(
			"duck_publish_retry_expired", self.company, "publish writer retry expired"
		)
		self.assertFalse(bench_slots.renew(self.company, "duck"))
		with (
			_freeze_time(NOW),
			patch.object(jobs.index_jobs, "chain_job_status", return_value="finished"),
		):
			self.assertEqual(build.recover_if_stale(self.company, self._expire(row)), "resumed")

	def test_publish_retry_already_expired_releases_slot_without_claiming(self):
		row = self._verify()
		self.assertTrue(bench_slots.renew(self.company, "duck"))
		self.enqueue.reset_mock()
		with (
			patch.object(build, "time", return_value=2800),
			patch.object(bench_slots, "claim") as claim,
		):
			outcome = build.publish(self.company, row.duck_build_id, row.duck_build_nonce, retry_until=2800)
		self.assertEqual(outcome, "retry_expired")
		claim.assert_not_called()
		self.enqueue.assert_not_called()
		self.assertFalse(bench_slots.renew(self.company, "duck"))
		self.alert.assert_called_once_with(
			"duck_publish_retry_expired", self.company, "publish writer retry expired"
		)

	def test_slices_use_captured_p_settings_change_between_slices(self):
		with patch.object(gate, "identity", side_effect=lambda *args: replace(self._identity(*args), p=0)):
			row = self._one_batch(self._start())
		_set_state(self.company, duck_p=3)
		row = self._slice(row)
		with files.connect(row.duck_build_file, writer=False) as conn:
			first = conn.execute(
				"SELECT g FROM due WHERE voucher = ? AND term_idx = 1", [self.invoices["same"]]
			)
			self.assertEqual(first.fetchone(), (Decimal("7"),))

	def test_publish_identity_changed_fails_without_failed_at_and_restarts(self):
		row = self._verify()
		new_token = uuid4().hex
		_set_state(self.company, cache_token=new_token)
		start = build.start_build

		def confirm_failed(company, reason, **kwargs):
			failed = self._row(company)
			self.assertEqual((failed.duck_build_status, failed.duck_reason), ("failed", "identity_changed"))
			self.assertIsNone(failed.duck_build_failed_at)
			return start(company, reason, **kwargs)

		with patch.object(build, "start_build", side_effect=confirm_failed):
			self.assertEqual(self._publish(row), "failed")
		new = self._row()
		self.assertEqual(new.duck_build_status, "building")
		self.assertEqual(new.duck_build_token, new_token)
		self.assertIsNone(new.duck_build_failed_at)
		self.assertNotIn("duck_build_failed", [call.args[0] for call in self.alert.call_args_list])

	def test_first_build_identity_written_to_pair(self):
		row = self._verify()
		self.assertEqual(self._publish(row), "published")
		pair = self._row()
		for field in ("format", "token", "settings_fp", "p"):
			self.assertEqual(getattr(pair, f"duck_{field}"), getattr(row, f"duck_build_{field}"))
		self.assertGreater(pair.duck_bytes, 0)
		self.assertEqual(pair.duck_bytes, pair.duck_published_bytes)

	def test_low_disk_and_enospc_abort_delete_build_file(self):
		with patch.object(files, "free_ok", return_value=False):
			self.assertEqual(build.start_build(self.company, "manual"), "stopped")
		self.assertEqual(self.names, [])
		row = self._start()
		with patch.object(build, "_replace_batch", side_effect=OSError(errno.ENOSPC, "disk")):
			failed = self._slice(row)
		self.assertEqual(failed.duck_build_status, "failed")
		self.assertIsNotNone(failed.duck_build_failed_at)
		self.assertFalse(files.path_of(row.duck_build_file).exists())
		self.assertIn("duck_low_disk", [call.args[0] for call in self.alert.call_args_list])

	def test_publish_low_disk_records_failure_and_backoff(self):
		row = self._verify()
		with (
			patch.object(gate, "site_ok", self.real_site_ok),
			patch.object(gate, "_site_failure", return_value=None),
			patch.object(files, "free_ok", return_value=False),
			patch.object(files, "copy") as copy_file,
		):
			self.assertEqual(self._publish(row), "failed")
		copy_file.assert_not_called()
		failed = self._row()
		self.assertEqual((failed.duck_build_status, failed.duck_reason), ("failed", "low_disk"))
		self.assertIsNotNone(failed.duck_build_failed_at)
		self.assertFalse(failed.duck_build_file or failed.duck_build_file2)
		self.assertEqual(build.start_build(self.company, "initial"), "refused")
		self.assertIn("duck_low_disk", [call.args[0] for call in self.alert.call_args_list])

	def test_stop_key_ends_slice_before_next_batch(self):
		row = self._start()
		self.enqueue.reset_mock()
		write_batch = build._replace_batch

		def stop(*args, **kwargs):
			write_batch(*args, **kwargs)
			self._set_stop_key()

		with (
			patch.object(build, "BATCH_VOUCHERS", 1),
			patch.object(build, "_replace_batch", side_effect=stop) as batch,
		):
			self.assertEqual(self._slice(row).duck_build_status, "building")
		batch.assert_called_once()
		self.enqueue.assert_not_called()

	def test_k48_left_out_in_file(self):
		row = self._verify()
		with files.connect(row.duck_build_file, writer=False) as conn:
			names = {name for (name,) in conn.execute("SELECT voucher FROM posting").fetchall()}
		kept = ("same", "return", "older", "internal_other", "internal_null", "internal_empty")
		self.assertEqual(names, {self.invoices[case] for case in kept})

	def test_same_name_si_and_pi_both_kept(self):
		row = self._verify()
		with files.connect(row.duck_build_file, writer=False) as conn:
			rows = conn.execute(
				"SELECT side FROM posting WHERE voucher = ? ORDER BY side", [self.invoices["same"]]
			)
			self.assertEqual(rows.fetchall(), [("Payable",), ("Receivable",)])

	def test_source_decimal_exact_and_null_is_opening(self):
		meter = RowMeter(None)
		[(header, terms)] = source.invoices(self.company, "Receivable", [self.invoices["same"]], meter=meter)
		self.assertEqual(header.base_net_total, EXACT)
		self.assertIsInstance(header.base_net_total, Decimal)
		self.assertTrue(header.is_opening)
		self.assertEqual((len(terms), meter.spent), (2, 3))
		row = self._verify()
		with files.connect(row.duck_build_file, writer=False) as conn:
			result = conn.execute(
				"SELECT n, is_opening FROM posting WHERE side = ? AND voucher = ?",
				["Receivable", self.invoices["same"]],
			)
			self.assertEqual(result.fetchone(), (EXACT, True))

	def test_source_return_has_no_terms(self):
		with patch.object(source.ledger_reads, "schedules", wraps=source.ledger_reads.schedules) as schedules:
			[(header, terms)] = source.invoices(
				self.company, "Receivable", [self.invoices["return"]], meter=RowMeter(None)
			)
		schedules.assert_not_called()
		self.assertTrue(header.is_return)
		self.assertEqual((header.base_grand_total, terms), (Decimal("-20"), []))

	def test_duplicate_schedule_idx_fails_candidate_without_names(self):
		row = self._start()
		term_name = f"{self.schedule}_same_2"
		query = "UPDATE `tabPayment Schedule` SET idx = %s WHERE name = %s"
		try:
			frappe.db.sql(query, (1, term_name))
			frappe.db.commit()
			self.enqueue.reset_mock()
			self.assertEqual(build.run_build_slice(self.company, row.duck_build_id), "failed")
			failed = self._row()
			self.assertEqual(failed.duck_build_status, "failed")
			self.assertEqual(failed.duck_reason, "schedule_idx_duplicate")
			self.assertIsNotNone(failed.duck_build_failed_at)
			self.alert.assert_called_once_with("duck_build_failed", self.company, "schedule_idx_duplicate")
			self.enqueue.assert_not_called()
		finally:
			frappe.db.sql(query, (2, term_name))
			frappe.db.commit()

	def test_heartbeat_skips_on_writer_busy(self):
		row = self._start()
		self.enqueue.reset_mock()
		with patch.object(build, "writer_lock", side_effect=WriterBusy):
			result = self._one_batch(row)
		self.assertEqual(result.duck_build_heartbeat, row.duck_build_heartbeat)
		self.enqueue.assert_called_once()

	def test_slice_metrics_line(self):
		row = self._start()
		with patch.object(build.metrics, "metrics_line") as line:
			self._slice(row)
		line.assert_called_once()
		self.assertEqual(line.call_args.args, ("duck_build_slice", self.company))
		self.assertEqual(line.call_args.kwargs["outcome"], "verifying")
		self.assertGreater(line.call_args.kwargs["rows"], 0)

	def test_resume_after_kill(self):
		row = self._start()
		context = multiprocessing.get_context("spawn")
		committed, resume = context.Event(), context.Event()
		child = context.Process(
			target=_paused_slice,
			args=(
				frappe.local.site,
				os.path.abspath(frappe.local.sites_path),
				self.root,
				self.company,
				row.duck_build_id,
				committed,
				resume,
			),
		)
		child.start()
		try:
			self.assertTrue(committed.wait(10), "The slice must commit a batch before the kill.")
		finally:
			if child.is_alive():
				child.kill()
			child.join(10)
		self.assertFalse(child.is_alive())
		with _freeze_time(NOW):
			self.assertEqual(build.recover_if_stale(self.company, self._expire(row)), "resumed")
		done = self._slice(row)
		self.assertEqual(done.duck_build_status, "verifying")
		with files.connect(done.duck_build_file, writer=False) as conn:
			keys_in_file = conn.execute("SELECT side, voucher FROM posting").fetchall()
		kept = ("same", "return", "older", "internal_other", "internal_null", "internal_empty")
		expected = {("Receivable", self.invoices[case]) for case in kept} | {
			("Payable", self.invoices["same"])
		}
		self.assertCountEqual(keys_in_file, expected)
