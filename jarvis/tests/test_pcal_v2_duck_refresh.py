# PLAN-QUESTION: D5 owns the request reader. D4 tests its file meta contract and gate.usable.
"""R1c-AC63. Refresh real files against committed Index State and invoice fixtures."""

import multiprocessing
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from erpnext.stock.doctype.item import item
from frappe import deferred_insert
from frappe.installer import update_site_config

from jarvis.payment_calendar import read_log, redis_slots
from jarvis.payment_calendar.duck import build, changes, constants, files, gate, jobs, refresh, source
from jarvis.payment_calendar.duck.lock import duck_lock
from jarvis.payment_calendar.duck.meter import RowMeter
from jarvis.payment_calendar.open_index import bench_slots, change_sources, keys, lock, metrics, state
from jarvis.payment_calendar.open_index.constants import OVERLAP, STATE_TABLE
from jarvis.payment_calendar.open_index.jobs import company_hash, major
from jarvis.tests._duckdb import close_default_connection
from jarvis.tests.payment_calendar_fixtures import is_calendar_test_site
from jarvis.tests.payment_calendar_test_keys import use_test_key
from jarvis.tests.pcal_v2_fixtures import V2Fixtures
from jarvis.tests.pcal_v2_jobs_in_test import JobsInTest
from jarvis.tests.pcal_v2_open_fixtures import freeze_site_time

NOW = datetime(2026, 12, 6, 12)
W0 = NOW - timedelta(minutes=10)
W1 = NOW - timedelta(minutes=5)
AR, AP = "Receivable", "Payable"
SI, PI = "Sales Invoice", "Purchase Invoice"

tearDownModule = close_default_connection


def _insert(table, **fields):
	columns = ", ".join(f"`{name}`" for name in fields)
	values = ", ".join("%s" for _ in fields)
	frappe.db.sql(f"INSERT INTO `{table}` ({columns}) VALUES ({values})", tuple(fields.values()))


def _update(table, name, **fields):
	assignments = ", ".join(f"`{column}` = %s" for column in fields)
	frappe.db.sql(f"UPDATE `{table}` SET {assignments} WHERE name = %s", (*fields.values(), name))
	frappe.db.commit()


def _site_path(original, root):
	def path(*parts):
		return str(root) if parts == ("private", constants.DIR_NAME) else original(*parts)

	return path


def _identity(company, row, meter=None):
	return gate.Identity(files.format_id(), row.cache_token, "settings", 2, company_hash(company))


@contextmanager
def _freeze_time(moment):
	clock = Mock(return_value=moment)

	def tick(delta):
		clock.return_value += delta

	with patch.object(refresh, "now_datetime", clock), patch.object(state, "now_datetime", clock):
		yield tick


def _reader(site, sites_path, root, name, nonce, ready, proceed, result, hold_open):
	frappe.init(site, sites_path=sites_path)
	try:
		with patch.object(frappe, "get_site_path", _site_path(frappe.get_site_path, root)):
			if not hold_open:
				ready.set()
				if not proceed.wait(10):
					raise TimeoutError
			with files.connect(name, writer=False) as conn:
				meta = files.read_meta(conn)
				result.send(meta["state"] == "clean" and meta["nonce"] == nonce)
				if hold_open:
					ready.set()
					if not proceed.wait(10):
						raise TimeoutError
	finally:
		result.close()
		frappe.destroy()


def _writer(site, sites_path, root, company, names, written, resume):
	frappe.init(site, sites_path=sites_path)
	frappe.connect()
	apply_batch = refresh._apply_batch

	def pause(*args, **kwargs):
		apply_batch(*args, **kwargs)
		written.set()
		if not resume.wait(10):
			raise TimeoutError

	try:
		with (
			patch.object(frappe, "get_site_path", _site_path(frappe.get_site_path, root)),
			patch.object(gate, "site_ok", return_value=(True, None)),
			patch.object(gate, "identity", _identity),
			patch.object(files, "free_ok", return_value=True),
			patch.object(changes, "changed_set", return_value=frozenset((AR, name) for name in names)),
			patch.object(changes, "turn_watermark", return_value=W1),
			patch.object(refresh, "BATCH_VOUCHERS", 1),
			patch.object(refresh, "_apply_batch", side_effect=pause),
			patch.object(frappe, "enqueue", return_value="job"),
			freeze_site_time(NOW, refresh, state),
		):
			refresh.run_turn(company)
	finally:
		frappe.destroy()


class TestDuckRefresh(JobsInTest, TestCase):
	@classmethod
	def setUpClass(cls):
		if not is_calendar_test_site():
			raise AssertionError("DuckDB refresh requires the disposable calendar test site.")
		prefix = f"_JPC2_{uuid4().hex[:12]}"
		cls.company, cls.peer, cls.idle, cls.unbuilt = (f"{prefix}-{tag}" for tag in "abcd")
		cls.companies = cls.company, cls.peer, cls.idle, cls.unbuilt
		cls.first, cls.second = f"{prefix}-first", f"{prefix}-second"
		cls.addClassCleanup(cls._delete_fixtures)
		for company in cls.companies:
			_insert(STATE_TABLE, name=company, company=company, cache_token="token", build_version=1)
		for doctype, name in ((SI, cls.first), (SI, cls.second), (PI, cls.first)):
			_insert(
				f"tab{doctype}",
				name=name,
				company=cls.company,
				docstatus=1,
				posting_date=NOW.date(),
				due_date=NOW.date(),
				grand_total="20",
				base_net_total="18",
				base_grand_total="20",
				is_opening="No",
			)
		frappe.db.commit()
		blank = state.get(cls.company)
		cls.defaults = {
			name: getattr(blank, name) for name in state.STATE_COLUMNS if name.startswith("duck_")
		}

	@classmethod
	def _delete_fixtures(cls):
		frappe.db.rollback()
		frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name IN %s", (cls.companies,))
		for doctype in (SI, PI):
			frappe.db.sql(f"DELETE FROM `tab{doctype}` WHERE name IN %s", ((cls.first, cls.second),))
		frappe.db.commit()

	def setUp(self):
		super().setUp()
		prefix = f"jarvis:pcal2:bench_build:test:{uuid4().hex}:"
		self.enterContext(patch.object(bench_slots, "_SLOT_PREFIX", prefix))
		slot_keys = [
			frappe.cache.make_key(f"{prefix}{index}", shared=True)
			for index in range(bench_slots.constants.BENCH_BUILD_SLOTS)
		]
		self.addCleanup(frappe.cache.execute_command, "DEL", *slot_keys)
		frappe.db.rollback()
		gate.clear()
		self.assertFalse(gate.stopped(), "The DuckDB stop key must be clear on the test site.")
		base = Path(frappe.get_site_path("private", constants.DIR_NAME)).absolute()
		base.mkdir(mode=0o700, exist_ok=True)
		area = TemporaryDirectory(prefix="_JPC2_", dir=base)
		self.addCleanup(area.cleanup)
		self.root = Path(area.name) / constants.DIR_NAME
		self.patch(frappe, "get_site_path", _site_path(frappe.get_site_path, self.root))
		self.patch(gate, "identity", _identity)
		self.site_ok = self.patch(gate, "site_ok", Mock(return_value=(True, None)))
		self.patch(files, "free_ok", Mock(return_value=True))
		self.enterContext(freeze_site_time(NOW, refresh, jobs, build, state))
		self.patch(source, "turn_watermark", Mock(return_value=W0))
		self.actual_changed_set = changes.changed_set
		self.scan = self.patch(changes, "changed_set", Mock(return_value=frozenset()))
		self.measure = self.patch(changes, "turn_watermark", Mock(return_value=W1))
		self.enqueue = self.patch(frappe, "enqueue", Mock(return_value="job"))
		self.actual_queue_alert = metrics.queue_alert
		self.alert = self.patch(metrics, "queue_alert", Mock())
		self.actual_start_build = build.start_build
		self.start = self.patch(build, "start_build", Mock(return_value="started"))
		active_companies = jobs._active_companies
		self.patch(
			jobs, "_active_companies", lambda now: [c for c in active_companies(now) if c in self.companies]
		)
		self.names = []
		new_name = files.new_name
		self.patch(files, "new_name", lambda: self.remember(new_name()))
		self.addCleanup(self.reset)
		self.owner = keys.key(self.company, "duck_turn_owner")
		self.misses = keys.key(self.company, "duck_flip_misses")
		self.a = self.b = None

	def patch(self, obj, name, value):
		patcher = patch.object(obj, name, value)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def reset(self):
		frappe.db.rollback()
		for name in self.names:
			with duck_lock(name):
				files.delete_family(name)
		for company in self.companies:
			_update(
				STATE_TABLE, company, **self.defaults, cache_token="token", build_version=1, last_opened=None
			)
			frappe.cache.execute_command(
				"DEL", keys.key(company, "duck_flip_misses"), keys.key(company, "duck_turn_owner")
			)
		_update(
			"tabSales Invoice",
			self.first,
			docstatus=1,
			grand_total="20",
			base_net_total="18",
			is_opening="No",
		)
		_update("tabPurchase Invoice", self.first, docstatus=1, is_opening="No")

	def remember(self, name):
		self.names.append(name)
		return name

	def row(self, company=None):
		frappe.db.rollback()
		return state.get(company or self.company)

	def pair(self, *seed):
		current = _identity(self.company, self.row())
		self.a, self.b = files.new_name(), files.new_name()
		self.pair_id, self.nonce = uuid4().hex, uuid4().hex
		for name in (self.a, self.b):
			with duck_lock(name):
				files.create(
					name,
					{
						"file_id": name,
						"build_id": self.pair_id,
						"company_digest": current.company_digest,
						"format": current.format,
						"token": current.token,
						"settings_fp": current.settings_fp,
						"p": current.p,
					},
				)
				with files.connect(name, writer=True) as conn:
					for side, invoice in seed:
						rows = source.invoices(self.company, side, [invoice], meter=RowMeter(None))
						build._replace_batch(conn, side, [invoice], rows, current.p, None)
					files.write_meta(conn, {"state": "clean", "nonce": self.nonce, "wm": W0})
		_update(
			STATE_TABLE,
			self.company,
			duck_pair_status="ready",
			duck_pair_id=self.pair_id,
			duck_active="a",
			duck_file_a=self.a,
			duck_file_b=self.b,
			duck_nonce_a=self.nonce,
			duck_nonce_b=self.nonce,
			duck_wm_a=W0,
			duck_wm_b=W0,
			duck_caught_up_at=W0,
			duck_format=current.format,
			duck_token=current.token,
			duck_settings_fp=current.settings_fp,
			duck_p=current.p,
			last_opened=NOW,
		)

	def meta(self, name):
		with files.connect(name, writer=False) as conn:
			return files.read_meta(conn)

	def write_meta(self, **fields):
		with duck_lock(self.b), files.connect(self.b, writer=True) as conn:
			files.write_meta(conn, fields)

	def book(self, name):
		with files.connect(name, writer=False) as conn:
			return conn.execute(
				"SELECT side, voucher, n, is_opening FROM posting ORDER BY side, voucher"
			).fetchall()

	def turn(self, *changed, **kwargs):
		self.scan.return_value = frozenset(changed)
		return frappe.get_attr(jobs.METHODS["turn"])(self.company, **kwargs)

	def continuation(self):
		with patch.multiple(refresh, BATCH_VOUCHERS=1, TURN_SLICE_S=0):
			self.assertEqual(self.turn((AR, self.first), (AR, self.second)), "continue")
		call = self.enqueue.call_args
		self.assertNotIn("job_id", call.kwargs)
		self.assertEqual(call.kwargs["queue"], "long")
		return call.kwargs["turn_id"]

	def child(self, ctx, target, *args):
		process = ctx.Process(
			target=target,
			args=(
				frappe.local.site,
				str(Path(frappe.local.sites_path).absolute()),
				self.root,
				*args,
			),
		)
		process.start()
		self.addCleanup(self.stop_child, process)
		return process

	@staticmethod
	def stop_child(process):
		if process.is_alive():
			process.kill()
		process.join(10)
		process.close()

	def reader(self, ctx, *, hold_open):
		ready, proceed = ctx.Event(), ctx.Event()
		result, sender = ctx.Pipe(duplex=False)
		self.addCleanup(result.close)
		process = self.child(ctx, _reader, self.b, self.nonce, ready, proceed, sender, hold_open)
		sender.close()
		self.assertTrue(ready.wait(10))
		return process, proceed, result

	def test_turn_replays_previous_turn(self):
		self.pair()
		stale_id = self.continuation()
		redis_slots.release(self.owner, stale_id)
		_update("tabSales Invoice", self.first, base_net_total="17")
		self.assertEqual(self.turn((AR, self.first), (AR, self.second)), "flipped")
		self.assertEqual(self.book(self.b)[0][2], Decimal("17"))
		self.start.assert_not_called()

	def test_nonce_written_last_crash_refused(self):
		self.pair()
		turn_id = self.continuation()
		dirty = self.meta(self.b)
		self.assertEqual((dirty["state"], dirty["nonce"], dirty["turn_id"]), ("dirty", self.nonce, turn_id))
		self.assertEqual(self.row().duck_active, "a")
		self.assertEqual(self.turn((AR, self.first), (AR, self.second), turn_id=turn_id), "flipped")
		clean = self.meta(self.b)
		self.assertEqual(clean["state"], "clean")
		self.assertNotEqual(clean["nonce"], self.nonce)

	def test_dirty_marker_in_first_batch_paused_reader_refuses(self):
		self.pair()
		ctx = multiprocessing.get_context("spawn")
		reader, proceed, result = self.reader(ctx, hold_open=False)
		written, resume = ctx.Event(), ctx.Event()
		writer = self.child(ctx, _writer, self.company, (self.first, self.second), written, resume)
		self.assertTrue(written.wait(10))
		writer.kill()
		writer.join(10)
		self.assertFalse(writer.is_alive())
		proceed.set()
		self.assertTrue(result.poll(10))
		self.assertFalse(result.recv())
		reader.join(10)
		self.assertEqual(reader.exitcode, 0)
		self.assertEqual(self.row().duck_active, "a")

	def test_crash_after_checkpoint_before_flip_replays_not_rebuild(self):
		self.pair()
		with patch.object(refresh, "_flip", side_effect=RuntimeError("test crash")):
			with self.assertRaises(RuntimeError):
				self.turn((AR, self.first))
		clean = self.meta(self.b)
		self.assertEqual((clean["state"], clean["base_nonce"]), ("clean", self.nonce))
		self.assertEqual(self.row().duck_active, "a")
		self.assertEqual(self.turn((AR, self.first)), "flipped")
		self.start.assert_not_called()

	def test_writer_busy_at_flip_replays_next_turn(self):
		self.pair()
		with (
			patch.object(build, "writer_lock", side_effect=lock.WriterBusy),
			patch.object(refresh, "sleep") as pause,
		):
			self.assertEqual(self.turn((AR, self.first)), "retry")
		self.assertEqual([call.args[0] for call in pause.call_args_list], list(constants.FLIP_BACKOFF_S))
		self.assertEqual(self.row().duck_active, "a")
		self.assertEqual(self.turn((AR, self.first)), "flipped")
		self.start.assert_not_called()

	def test_older_dirty_copy_with_valid_cursor_rebuilds(self):
		self.pair()
		self.write_meta(
			state="dirty", nonce="older", base_nonce="older", applied_through='["Receivable","x"]'
		)
		self.assertEqual(self.turn(), "rebuild")
		self.start.assert_called_once_with(self.company, "inactive_unreadable")

	def test_restored_older_inactive_file_not_replayed_rebuild(self):
		self.pair()
		self.write_meta(nonce="older", base_wm=W0, wm=W0)
		self.assertEqual(self.turn(), "rebuild")
		self.start.assert_called_once_with(self.company, "inactive_unreadable")

	def test_missing_inactive_file_not_created_rebuild(self):
		self.pair()
		with duck_lock(self.b):
			files.delete_family(self.b)
		self.assertEqual(self.turn(), "rebuild")
		self.assertFalse(files.path_of(self.b).exists())
		self.start.assert_called_once_with(self.company, "inactive_unreadable")

	def test_purge_between_target_choice_and_open_file_stays_absent(self):
		self.pair()

		@contextmanager
		def purge_before_lock(name):
			with duck_lock(name):
				files.delete_family(name)
				frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name = %s", (self.company,))
				frappe.db.commit()
			with duck_lock(name) as grant:
				yield grant

		try:
			with (
				patch.object(refresh, "duck_lock", purge_before_lock),
				patch.object(files, "connect") as connect,
			):
				self.assertEqual(self.turn(), "superseded")
			connect.assert_not_called()
			self.assertFalse(files.path_of(self.b).exists())
		finally:
			_insert(
				STATE_TABLE, name=self.company, company=self.company, cache_token="token", build_version=1
			)
			frappe.db.commit()

	def test_rebuild_published_between_close_and_flip_superseded(self):
		self.pair()
		original = refresh._flip

		def replace_pair(*args, **kwargs):
			_update(STATE_TABLE, self.company, duck_pair_id=uuid4().hex)
			return original(*args, **kwargs)

		with patch.object(refresh, "_flip", side_effect=replace_pair):
			self.assertEqual(self.turn(), "superseded")
		self.assertEqual(self.row().duck_active, "a")
		self.assertEqual(self.row().duck_wm_b, W0)

	def test_flip_same_txn_as_wm(self):
		self.pair()
		with patch.object(state, "save", wraps=state.save) as save:
			self.assertEqual(self.turn(), "flipped")
		save.assert_called_once()
		fields = save.call_args.args[2]
		self.assertEqual((fields["duck_active"], fields["duck_wm_b"]), ("b", W1))
		self.assertEqual(fields["duck_nonce_b"], self.meta(self.b)["nonce"])
		self.assertEqual(fields["duck_bytes"], files.size(self.a) + files.size(self.b))
		self.assertEqual(self.row().duck_wm_b, W1)

	def test_turn_wm_kept_across_delayed_continuation(self):
		with _freeze_time(NOW) as tick:
			self.measure.side_effect = lambda: refresh.now_datetime() - (NOW - W1)
			self.pair()
			turn_id = self.continuation()
			tick(timedelta(minutes=1))
			_update("tabSales Invoice", self.first, base_net_total="19")
			tick(timedelta(minutes=1))
			self.assertEqual(self.turn((AR, self.first), (AR, self.second), turn_id=turn_id), "flipped")
			self.measure.assert_called_once()
			self.assertEqual(self.row().duck_wm_b, W1)
			self.assertEqual(self.row().duck_caught_up_at, NOW + timedelta(minutes=2))
			self.assertEqual(self.book(self.b)[0][2], Decimal("18"))
			self.assertEqual(self.turn((AR, self.first)), "flipped")
			self.assertEqual(self.turn((AR, self.first)), "flipped")
			self.assertEqual(self.scan.call_args.args[1], W1 - OVERLAP)
			self.assertEqual(self.book(self.b)[0][2], Decimal("19"))

	def test_second_fresh_turn_with_live_owner_none(self):
		self.pair()
		turn_id = self.continuation()
		self.assertEqual(self.turn(), "none")
		self.assertEqual(frappe.cache.execute_command("GET", self.owner), turn_id.encode())

	def test_continuation_with_lost_owner_superseded_no_flip(self):
		self.pair()
		turn_id = self.continuation()
		frappe.cache.execute_command("SET", self.owner, "new", "EX", constants.TURN_OWNER_TTL_S)
		self.assertEqual(self.turn(turn_id=turn_id), "superseded")
		self.assertEqual(self.row().duck_active, "a")
		self.assertEqual(frappe.cache.execute_command("GET", self.owner), b"new")

	def test_queued_continuation_after_owner_ttl_reclaims_and_continues(self):
		with _freeze_time(NOW) as tick:
			self.pair()
			turn_id = self.continuation()
			tick(timedelta(seconds=constants.TURN_OWNER_TTL_S + 1))
			# Redis uses its own clock. Delete the owner to model its expiry.
			frappe.cache.execute_command("DEL", self.owner)
			with patch.object(source, "invoices", wraps=source.invoices) as read:
				self.assertEqual(self.turn((AR, self.first), (AR, self.second), turn_id=turn_id), "flipped")
			self.assertEqual(list(read.call_args.args[2]), [self.second])
			self.assertIsNone(frappe.cache.execute_command("GET", self.owner))

	def test_reclaimed_continuation_with_other_meta_turn_superseded(self):
		self.pair()
		turn_id = self.continuation()
		frappe.cache.execute_command("DEL", self.owner)
		self.write_meta(turn_id="new")
		self.assertEqual(self.turn(turn_id=turn_id), "superseded")
		self.assertEqual(self.meta(self.b)["turn_id"], "new")
		self.assertEqual(self.row().duck_active, "a")
		self.assertIsNone(frappe.cache.execute_command("GET", self.owner))

	def test_turn_closes_file_and_lock_before_start_build(self):
		self.pair()

		def start(company, reason):
			self.assertEqual(company, self.company)
			self.assertEqual(frappe.db.transaction_writes, 0)
			with duck_lock(self.b), files.connect(self.b, writer=True):
				pass

		self.start.side_effect = start
		self.scan.return_value = changes.Overflow()
		self.assertEqual(refresh.run_turn(self.company), "rebuild")
		self.write_meta(file_id=self.a)
		self.assertEqual(self.turn(), "rebuild")
		self.assertEqual(
			[call.args[1] for call in self.start.call_args_list], ["turn_size", "inactive_unreadable"]
		)

	def test_turn_owner_key_has_company_prefix(self):
		self.pair()
		with patch.object(redis_slots, "claim", wraps=redis_slots.claim) as claim:
			self.assertEqual(self.turn(), "flipped")
		self.assertEqual(claim.call_args.args[0], self.owner)
		self.assertEqual(claim.call_args.args[2], constants.TURN_OWNER_TTL_S)

	def test_reader_holding_inactive_retry_backoff(self):
		self.pair()
		ctx = multiprocessing.get_context("spawn")
		reader, proceed, result = self.reader(ctx, hold_open=True)
		self.assertTrue(result.poll(10))
		self.assertTrue(result.recv())
		with patch.object(refresh, "sleep") as pause:
			self.assertEqual(self.turn(), "retry")
		self.assertEqual([call.args[0] for call in pause.call_args_list], list(constants.FLIP_BACKOFF_S))
		proceed.set()
		reader.join(10)
		self.assertEqual(reader.exitcode, 0)
		self.assertEqual(self.turn(), "flipped")

	def test_flip_stall_alert_and_live_after_2_turns(self):
		self.pair()

		def usable():
			return gate.usable(self.company, self.row(), NOW, "duck-refresh-test", RowMeter(None))

		with patch.object(build, "writer_lock", side_effect=lock.WriterBusy), patch.object(refresh, "sleep"):
			self.assertEqual(self.turn(), "retry")
			self.assertTrue(usable().ok)
			self.alert.assert_not_called()
			self.assertEqual(self.turn(), "retry")
		self.assertEqual(usable().code, "stale")
		self.assertEqual(usable().action.arg, "duck_flip_stalled")
		self.alert.assert_called_once()
		self.assertEqual(self.alert.call_args.args[0], "duck_flip_stalled")
		self.assertEqual(self.turn(), "flipped")
		self.assertIsNone(frappe.cache.execute_command("GET", self.misses))
		self.assertTrue(usable().ok)

	def test_flip_miss_counter_expires(self):
		refresh._flip_missed(self.company)
		self.assertEqual(frappe.cache.execute_command("GET", self.misses), b"1")
		ttl = frappe.cache.execute_command("TTL", self.misses)
		tick_s = 8 * 60  # Worst scheduled gap on v16.
		self.assertGreater(ttl, tick_s * constants.FLIP_STALL_TURNS)
		self.assertLessEqual(ttl, 20 * 60)
		# Advance the Redis expiry by one tick without waiting.
		frappe.cache.execute_command("EXPIRE", self.misses, ttl - tick_s)
		self.assertEqual(frappe.cache.execute_command("GET", self.misses), b"1")
		refresh._flip_missed(self.company)
		self.assertEqual(frappe.cache.execute_command("GET", self.misses), b"2")
		self.assertGreater(frappe.cache.execute_command("TTL", self.misses), ttl - tick_s)
		self.alert.assert_called_once_with("duck_flip_stalled", self.company, "duck_turn")

	def test_turn_duplicate_schedule_idx_marks_unusable_once(self):
		use_test_key(self)
		self.pair()
		digest = read_log.company_digest(self.company)
		window = read_log._window_key("pcal2:duck_unusable", digest)
		self.addCleanup(frappe.cache.delete, window)
		self.alert.side_effect = self.actual_queue_alert
		with (
			patch.object(source, "invoices", side_effect=source.DuplicateScheduleIndex),
			patch.object(frappe, "log_error") as log,
		):
			for attempt in range(2):
				if attempt:
					_update(STATE_TABLE, self.company, duck_pair_status="ready")
				self.assertEqual(self.turn((AR, self.first)), "unusable")
				row = self.row()
				self.assertEqual(
					(row.duck_pair_status, row.duck_reason), ("unusable", "schedule_idx_duplicate")
				)
				self.assertEqual(row.duck_active, "a")
		log.assert_called_once_with(
			title=metrics.error_title("duck_unusable"), message=f"company={digest} schedule_idx_duplicate"
		)
		self.enqueue.assert_not_called()

	def test_empty_turn_still_flips(self):
		self.pair()
		self.assertEqual(self.turn(), "flipped")
		self.assertEqual(self.row().duck_active, "b")
		self.assertEqual(self.row().duck_wm_b, W1)
		self.assertEqual(self.book(self.b), [])

	def test_bounded_turn_continues_then_flips(self):
		self.pair()
		turn_id = self.continuation()
		self.assertEqual(len(self.book(self.b)), 1)
		self.assertEqual(self.turn((AR, self.first), (AR, self.second), turn_id=turn_id), "flipped")
		self.assertEqual(len(self.book(self.b)), 2)

	def test_large_changed_set_rebuilds(self):
		self.pair()
		self.scan.return_value = changes.Overflow()
		self.assertEqual(refresh.run_turn(self.company), "rebuild")
		self.assertEqual(self.scan.call_args.args[2], constants.TURN_CHANGED_MAX)
		self.start.assert_called_once_with(self.company, "turn_size")
		_update(
			STATE_TABLE,
			self.company,
			duck_reason="turn_size",
			duck_build_status="building",
			duck_build_heartbeat=NOW,
		)
		self.scan.reset_mock()
		self.assertEqual(refresh.run_turn(self.company), "none")
		self.scan.assert_not_called()

	def test_not_qualifying_after_change_deleted(self):
		self.pair((AR, self.first))
		_update("tabSales Invoice", self.first, grand_total="0")
		self.assertEqual(self.turn((AR, self.first)), "flipped")
		self.assertEqual(self.book(self.b), [])
		with files.connect(self.b, writer=False) as conn:
			self.assertEqual(conn.execute("SELECT COUNT(*) FROM due").fetchone()[0], 0)

	def test_pi_is_opening_toggle_after_ral_one_turn(self):
		cases = [(AP, PI)]
		if major() == "15":
			cases.append((AR, SI))
		self.pair(*[(side, self.first) for side, _ in cases])
		name = f"{self.company}-ral"
		try:
			_insert(
				"tabRepost Accounting Ledger",
				name=name,
				company=self.company,
				docstatus=1,
				creation=NOW,
				modified=NOW,
			)
			for index, (_, doctype) in enumerate(cases):
				_update(f"tab{doctype}", self.first, is_opening="Yes")
				_insert(
					"tabRepost Accounting Ledger Items",
					name=f"{name}-{index}",
					parent=name,
					parenttype=change_sources.RAL,
					parentfield="items",
					voucher_type=doctype,
					voucher_no=self.first,
				)
			frappe.db.commit()
			with patch.object(changes, "changed_set", self.actual_changed_set):
				self.assertEqual(refresh.run_turn(self.company), "flipped")
			self.assertEqual({row[0] for row in self.book(self.b)}, {side for side, _ in cases})
			self.assertTrue(all(row[3] for row in self.book(self.b)))
		finally:
			frappe.db.sql("DELETE FROM `tabRepost Accounting Ledger Items` WHERE parent = %s", (name,))
			frappe.db.sql("DELETE FROM `tabRepost Accounting Ledger` WHERE name = %s", (name,))
			frappe.db.commit()

	def test_cancel_removed(self):
		self.enterContext(freeze_site_time(NOW, item))
		fx = V2Fixtures(f"_JPC2_{uuid4().hex[:12]}")
		original_company = self.company
		self.company = fx.company
		has_immutable = frappe.get_meta("Accounts Settings").has_field("enable_immutable_ledger")
		try:
			_insert(STATE_TABLE, name=fx.company, company=fx.company, cache_token="token", build_version=1)
			for immutable in (True, False) if has_immutable else (False,):
				with self.subTest(immutable=immutable):
					mode = fx.immutable_ledger(immutable) if has_immutable else nullcontext()
					with mode:
						invoice = fx.invoice(terms=0)
						frappe.db.commit()
						self.pair((AR, invoice.name))
						self.assertEqual(len(self.book(self.b)), 1)
						fx.cancel_with_payment_unlink(invoice)
					frappe.db.sql(
						"UPDATE `tabPayment Ledger Entry` SET creation = %s, modified = %s "
						"WHERE company = %s AND voucher_type = %s AND voucher_no = %s",
						(NOW, NOW, fx.company, SI, invoice.name),
					)
					frappe.db.commit()
					with patch.object(changes, "changed_set", self.actual_changed_set):
						self.assertEqual(refresh.run_turn(fx.company), "flipped")
					self.assertEqual(self.book(self.b), [])
		finally:
			self.company = original_company
			frappe.db.sql(f"DELETE FROM `{STATE_TABLE}` WHERE name = %s", (fx.company,))
			fx.cleanup()
			frappe.db.commit()

	def test_same_name_si_pi_cancel_one(self):
		self.pair((AR, self.first), (AP, self.first))
		_update("tabSales Invoice", self.first, docstatus=2)
		self.assertEqual(self.turn((AR, self.first)), "flipped")
		self.assertEqual(self.book(self.b), [(AP, self.first, Decimal("18"), False)])
		with files.connect(self.b, writer=False) as conn:
			self.assertEqual(conn.execute("SELECT side FROM due").fetchall(), [(AP,)])

	def test_identity_change_turn_starts_rebuild(self):
		self.pair()
		_update(STATE_TABLE, self.company, cache_token="new")
		self.assertEqual(self.turn(), "rebuild")
		self.start.assert_called_once_with(
			self.company, "identity", rebuild_fp=_identity(self.company, self.row()).fp
		)
		self.scan.assert_not_called()

	def test_delta_not_blocked_by_long_turn(self):
		self.pair()
		original = changes.changed_set

		def delta_can_write(*args, **kwargs):
			with lock.writer_lock(self.company) as grant:
				row = state.begin_write(grant)
				state.save(grant, row, {"last_opened": NOW})
				frappe.db.commit()
			return original(*args, **kwargs)

		with patch.object(changes, "changed_set", side_effect=delta_can_write):
			self.assertEqual(self.turn((AR, self.first)), "flipped")

	def test_stop_key_ends_turn_before_next_batch(self):
		self.pair()
		prior = frappe.get_site_config().get(constants.DISABLE_KEY)
		self.addCleanup(update_site_config, constants.DISABLE_KEY, "None" if prior is None else prior)
		apply_batch = refresh._apply_batch

		def stop(*args, **kwargs):
			apply_batch(*args, **kwargs)
			update_site_config(constants.DISABLE_KEY, 1)

		with (
			patch.object(refresh, "BATCH_VOUCHERS", 1),
			patch.object(refresh, "_apply_batch", side_effect=stop),
		):
			self.assertEqual(self.turn((AR, self.first), (AR, self.second)), "stopped")
		update_site_config(constants.DISABLE_KEY, "None" if prior is None else prior)
		self.assertEqual(self.meta(self.b)["state"], "dirty")
		self.assertEqual(len(self.book(self.b)), 1)
		self.assertEqual(self.row().duck_active, "a")
		self.enqueue.assert_not_called()

	def test_turn_metrics_line(self):
		self.pair()
		with patch.object(metrics, "metrics_line") as line, patch.object(metrics, "flush_alerts") as flush:
			self.assertEqual(self.turn((AR, self.first)), "flipped")
		line.assert_called_once()
		self.assertEqual(line.call_args.args[:2], ("duck_turn", self.company))
		self.assertEqual(line.call_args.kwargs["outcome"], "flipped")
		self.assertGreater(line.call_args.kwargs["rows"], 0)
		self.assertIn("ms", line.call_args.kwargs)
		flush.assert_called_once()

	def test_scheduled_turns_stop_key_first_no_query(self):
		prior = frappe.get_site_config().get(constants.DISABLE_KEY)
		self.addCleanup(update_site_config, constants.DISABLE_KEY, "None" if prior is None else prior)
		update_site_config(constants.DISABLE_KEY, 1)
		with patch.object(frappe.db, "sql") as sql:
			jobs.scheduled_turns()
		sql.assert_not_called()
		self.site_ok.assert_not_called()

	def test_scheduled_turns_first_build_for_active_ready_company_only(self):
		_update(STATE_TABLE, self.company, last_opened=NOW)
		_update(STATE_TABLE, self.idle, last_opened=NOW - constants.ACTIVE_FOR - timedelta(seconds=1))
		_update(STATE_TABLE, self.unbuilt, last_opened=NOW, build_version=0)
		jobs.scheduled_turns()
		self.start.assert_called_once_with(self.company, "initial")

	def test_scheduled_turns_ready_pair_enqueues_turn(self):
		self.pair()
		jobs.scheduled_turns()
		self.start.assert_not_called()
		self.assertEqual(self.enqueue.call_count, 1)
		call = self.enqueue.call_args
		self.assertEqual(call.args[0], "jarvis.payment_calendar.duck.job_entries.job_turn")
		self.assertEqual(call.kwargs["queue"], "long")
		self.assertFalse(call.kwargs["enqueue_after_commit"])
		self.assertTrue(call.kwargs["job_id"].startswith(f"pcal2:duck_turn:{company_hash(self.company)}:"))

	def test_scheduled_turns_respects_fresh_build_backoff_and_site_builds(self):
		_update(
			STATE_TABLE, self.company, last_opened=NOW, duck_build_status="building", duck_build_heartbeat=NOW
		)
		_update(STATE_TABLE, self.peer, last_opened=NOW, duck_build_failed_at=NOW)
		_update(STATE_TABLE, self.idle, last_opened=NOW)
		with patch.object(build, "start_build", wraps=self.actual_start_build) as start:
			jobs.scheduled_turns()
		start.assert_called_once_with(self.idle, "initial")
		self.assertNotEqual(self.row(self.idle).duck_build_status, "building")
		self.enqueue.assert_not_called()

	def test_scheduled_turns_recovers_stale_build(self):
		self.pair()
		_update(
			STATE_TABLE,
			self.company,
			duck_build_status="verifying",
			duck_build_heartbeat=W0 - constants.BUILD_STALE,
		)
		with patch.object(build, "recover_if_stale", return_value="resumed") as recover:
			jobs.scheduled_turns()
		recover.assert_called_once()
		self.assertEqual(recover.call_args.args[0], self.company)
		self.assertEqual(self.enqueue.call_args.args[0], "jarvis.payment_calendar.duck.job_entries.job_turn")

	def test_scheduled_turns_no_active_company_no_site_ok_no_import(self):
		jobs.scheduled_turns()
		self.site_ok.assert_not_called()
		self.start.assert_not_called()

	def test_scheduled_turns_error_in_one_company_next_started(self):
		_update(STATE_TABLE, self.company, last_opened=NOW)
		_update(STATE_TABLE, self.peer, last_opened=NOW)
		error_type = type(f"DuckTest{uuid4().hex}", (RuntimeError,), {})
		outcomes = []

		def start(company, reason):
			if company == self.company:
				frappe.db.sql(
					f"UPDATE `{STATE_TABLE}` SET duck_reason = %s WHERE name = %s", ("uncommitted", company)
				)
				raise error_type(company)
			outcomes.append(self.actual_start_build(company, reason))

		with (
			patch.object(build, "start_build", side_effect=start),
			patch.object(deferred_insert, "queue_prefix", f"{self.company}_insert_queue_for_"),
			patch.object(frappe, "log_error", wraps=frappe.log_error) as log,
		):
			jobs.scheduled_turns()
			log.assert_called_once()
			self.assertTrue(log.call_args.kwargs["defer_insert"])
			self.assertNotIn(self.company, log.call_args.kwargs["message"])
			deferred_insert.save_to_db()
			frappe.db.commit()
		logs = frappe.db.sql(
			"SELECT name FROM `tabError Log` WHERE error LIKE %s", (f"%{error_type.__name__}%",)
		)
		try:
			self.assertEqual(len(logs), 1)
			self.assertEqual(outcomes, ["started"])
			self.assertIsNone(self.row().duck_reason)
		finally:
			for (name,) in logs:
				frappe.db.sql("DELETE FROM `tabError Log` WHERE name = %s", (name,))
			frappe.db.commit()
